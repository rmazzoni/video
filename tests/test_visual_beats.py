import os
import unittest
from unittest.mock import patch

from prompts.ollama_runtime import (
    is_loopback_host,
    is_openai_compatible_host,
    model_is_available,
    normalize_ollama_host,
    openai_compatible_base,
    parse_model_json,
)
from prompts.beat_feedback import (
    beats_differ,
    extract_guidance_text,
    format_correction_examples,
    record_correction,
)
from prompts.model_prompt_service import (
    LOCKED_BEAT_INSTRUCTION,
    ModelPromptService,
    PROMPT_ONLY_SCHEMA,
    beat_needs_profile_defaults,
    build_prompt_user_payload,
    wrap_project_profile,
)
from prompts.prompt_builder import (
    PromptBuilder,
    join_prompt_parts,
    structure_prompt_for_model,
)
from prompts.visual_identity import apply_visual_identity
from prompts.project_profiles import load_project_profiles
from prompts.prompt_grounding import check_prompt
from prompts.visual_styles import (
    ROME_SOFTLY_STYLE_SENTENCE,
    visual_style_instruction,
    visual_style_prompt_anchor,
)
from prompts.visual_beats import (
    VisualBeat,
    align_prompt_rows_to_beats,
    beats_as_dicts,
    build_extraction_messages,
    coerce_beat_index,
    dedupe_beats,
    compact_visual_quote,
    ensure_prompt_rows_for_beats,
    fallback_beat,
    fallback_beats,
    find_prompt_row,
    is_visual_moment,
    normalize_stored_beats,
    prompt_row_is_ready,
    quote_in_narration,
    recover_source_quote,
    slot_is_grounded,
    stub_prompt_row,
    sync_model_prompts_to_beats,
    upsert_prompt_row,
    validate_extracted_beats,
)


NARRATION = (
    "Il pescatore cammina sul molo all'alba. "
    "Le reti sono stese a asciugare."
)


class QuoteLockTests(unittest.TestCase):
    def test_quote_must_be_verbatim_substring(self):
        self.assertTrue(quote_in_narration("Il pescatore cammina sul molo all'alba.", NARRATION))
        self.assertTrue(quote_in_narration("  IL  PESCATORE  cammina sul molo all'alba. ", NARRATION))
        self.assertFalse(quote_in_narration("A fisherman walks on a pier at dawn.", NARRATION))

    def test_slot_grounding_uses_source_language(self):
        quote = "Il pescatore cammina sul molo all'alba."
        self.assertTrue(slot_is_grounded("pescatore", quote))
        self.assertTrue(slot_is_grounded("cammina sul molo", quote))
        self.assertFalse(slot_is_grounded("un diplomatico con smartphone", quote))


class ValidationTests(unittest.TestCase):
    def test_drops_ungrounded_quote_and_invented_slots(self):
        raw = [
            {
                "source_quote": "A diplomat shakes hands in a marble hall",
                "subject": "a diplomat",
                "action": "shakes hands",
                "setting": "marble hall",
                "objects": ["smartphone"],
                "beat": "A diplomat shakes hands in a marble hall.",
            },
            {
                "source_quote": "Il pescatore cammina sul molo all'alba.",
                "subject": "il pescatore",
                "action": "cammina sul molo",
                "setting": "all'alba",
                "objects": ["molo"],
                "beat": "A fisherman walks along the pier at dawn.",
            },
        ]
        beats = validate_extracted_beats(raw, NARRATION, limit=3)
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0].source_quote, "Il pescatore cammina sul molo all'alba.")
        self.assertIn("fisherman", beats[0].beat.lower())

    def test_clears_invented_slots_but_keeps_grounded_quote(self):
        raw = [{
            "source_quote": "Il pescatore cammina sul molo all'alba.",
            "subject": "a senator",
            "action": "holds a tablet",
            "setting": "glass boardroom",
            "objects": ["hologram"],
            "beat": "A senator holds a glowing hologram in a glass boardroom.",
        }]
        beats = validate_extracted_beats(raw, NARRATION, limit=3)
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0].subject, "")
        self.assertEqual(beats[0].action, "")
        self.assertEqual(beats[0].objects, [])
        self.assertEqual(beats[0].beat, "Il pescatore cammina sul molo all'alba.")

    def test_does_not_pad_to_maximum(self):
        raw = [{
            "source_quote": "Il pescatore cammina sul molo all'alba.",
            "subject": "il pescatore",
            "action": "cammina",
            "setting": "molo",
            "objects": [],
            "beat": "A fisherman walks on the pier.",
        }]
        beats = validate_extracted_beats(raw, NARRATION, limit=3)
        self.assertEqual(len(beats), 1)

    def test_dedupes_overlapping_quotes(self):
        first = VisualBeat(
            beat="A fisherman walks on the pier.",
            source_quote="Il pescatore cammina sul molo all'alba.",
        )
        second = VisualBeat(
            beat="A fisherman at dawn.",
            source_quote="Il pescatore cammina sul molo all'alba",
        )
        kept = dedupe_beats([first, second])
        self.assertEqual(len(kept), 1)

    def test_one_sentence_scene_caps_at_one_beat(self):
        narration = "Il pescatore cammina sul molo all'alba."
        raw = [
            {
                "source_quote": "Il pescatore cammina sul molo all'alba.",
                "subject": "il pescatore",
                "action": "cammina",
                "setting": "molo",
                "objects": [],
                "beat": "A fisherman walks on the pier.",
            },
            {
                "source_quote": "Il pescatore cammina sul molo all'alba.",
                "subject": "il pescatore",
                "action": "cammina",
                "setting": "alba",
                "objects": [],
                "beat": "Dawn light on the pier.",
            },
        ]
        beats = validate_extracted_beats(raw, narration, limit=3)
        self.assertEqual(len(beats), 1)

    def test_fallback_when_nothing_is_grounded(self):
        beats = validate_extracted_beats([], NARRATION, limit=3)
        self.assertEqual(len(beats), 2)
        self.assertTrue(quote_in_narration(beats[0].source_quote, NARRATION))
        self.assertTrue(quote_in_narration(beats[1].source_quote, NARRATION))
        self.assertEqual(beats[0].beat, fallback_beat(NARRATION).beat)

    def test_long_scene_keeps_distinct_quotes(self):
        narration = (
            "The drone strike hit the convoy at four in the morning local time. "
            "Eight vehicles. UAE funded Sudanese RSF militia fighters moving through "
            "a contested corridor in southwestern Sudan."
        )
        raw = [
            {
                "source_quote": "The drone strike hit the convoy at four in the morning local time.",
                "subject": "drone strike",
                "action": "hit the convoy",
                "setting": "four in the morning",
                "objects": ["convoy"],
                "beat": "A drone strike hits a convoy at four in the morning.",
            },
            {
                "source_quote": "UAE funded Sudanese RSF militia fighters moving through a contested corridor in southwestern Sudan.",
                "subject": "RSF militia fighters",
                "action": "moving through a contested corridor",
                "setting": "southwestern Sudan",
                "objects": [],
                "beat": "RSF militia fighters move through a contested corridor in southwestern Sudan.",
            },
        ]
        beats = validate_extracted_beats(raw, narration, limit=3)
        self.assertEqual(len(beats), 2)

    def test_whole_narration_is_not_kept_as_the_beat(self):
        narration = (
            "The Saudi-UAE secret war that nobody is talking about just became kinetic, "
            "and the specific implications of that kinetic escalation for the Gulf "
            "Cooperation Council, for the Islamic Military Coalition, and for the "
            "broader regional security architecture that MBS has been building."
        )
        raw = [{
            "source_quote": narration,
            "subject": "Saudi-UAE war",
            "action": "became kinetic",
            "setting": "",
            "objects": [],
            "beat": narration,
        }]
        beats = validate_extracted_beats(raw, narration, limit=3)
        self.assertTrue(all(b.source_quote != narration for b in beats))
        self.assertTrue(all(len(b.source_quote) < len(narration) for b in beats))

    def test_commentary_runon_can_yield_no_beats(self):
        narration = (
            "Let us now examine the broader pattern of Saudi UAE competition and why "
            "the kinetic escalation in Sudan represents a qualitative threshold "
            "crossing rather than just a quantitative increase in the existing "
            "financial and political rivalry between the two states."
        )
        beats = validate_extracted_beats([], narration, limit=3)
        self.assertEqual(beats, [])

    def test_whole_paragraph_quote_is_dropped_as_too_broad(self):
        narration = (
            "The drone strike hit the convoy at four in the morning local time. "
            "Eight vehicles. UAE funded Sudanese RSF militia fighters moving through "
            "a contested corridor in southwestern Sudan."
        )
        raw = [{
            "source_quote": narration,
            "subject": "drone strike",
            "action": "hit the convoy",
            "setting": "Sudan",
            "objects": ["vehicles"],
            "beat": "A drone strike hits a convoy in Sudan.",
        }]
        beats = validate_extracted_beats(raw, narration, limit=3)
        self.assertGreaterEqual(len(beats), 2)
        self.assertTrue(all(len(beat.source_quote) < len(narration) for beat in beats))

    def test_recovers_near_verbatim_quote_to_a_sentence(self):
        recovered = recover_source_quote(
            "The drone strike hit the convoy at 4 in the morning",
            "The drone strike hit the convoy at four in the morning local time. Eight vehicles.",
        )
        self.assertEqual(
            recovered,
            "The drone strike hit the convoy at four in the morning local time.",
        )

    def test_fallback_beats_uses_multiple_sentences(self):
        beats = fallback_beats(NARRATION, limit=3)
        self.assertEqual(len(beats), 2)

    def test_rejects_negation_and_abstract_commentary(self):
        narration = (
            "The drone strike hit the convoy at four in the morning local time. "
            "It was not an Iranian drone. It was not a Russian supplied weapon. "
            "The UAE does not have a formal army in Sudan. "
            "The UAE's RSF relationship in Sudan has been providing Abu Dhabi "
            "with specific strategic assets that the broader MBS master plan "
            "directly competes with."
        )
        raw = [
            {
                "source_quote": "It was not an Iranian drone.",
                "subject": "drone",
                "action": "was not",
                "setting": "",
                "objects": ["drone"],
                "beat": "It was not an Iranian drone.",
            },
            {
                "source_quote": "The UAE does not have a formal army in Sudan.",
                "subject": "UAE",
                "action": "does not have",
                "setting": "Sudan",
                "objects": ["army"],
                "beat": "The UAE does not have a formal army in Sudan.",
            },
            {
                "source_quote": (
                    "The UAE's RSF relationship in Sudan has been providing Abu Dhabi "
                    "with specific strategic assets that the broader MBS master plan "
                    "directly competes with."
                ),
                "subject": "UAE",
                "action": "providing assets",
                "setting": "Sudan",
                "objects": [],
                "beat": "The UAE RSF relationship provides strategic assets.",
            },
            {
                "source_quote": "The drone strike hit the convoy at four in the morning local time.",
                "subject": "drone strike",
                "action": "hit the convoy",
                "setting": "four in the morning",
                "objects": ["convoy"],
                "beat": "A drone strike hits a convoy at four in the morning.",
            },
        ]
        beats = validate_extracted_beats(raw, narration, limit=4)
        self.assertEqual(len(beats), 1)
        self.assertIn("convoy", beats[0].source_quote.lower())
        self.assertFalse(is_visual_moment("It was not a Russian supplied weapon."))
        self.assertFalse(is_visual_moment(
            "The first choice is more sustainable but more costly for UAE political "
            "identity and for MBC's domestic standing as the leader who built UAE "
            "strategic independence."
        ))
        self.assertFalse(is_visual_moment(
            "The Gulf's internal political dynamics are entering a period of stress."
        ))
        self.assertTrue(is_visual_moment(
            "UAE funded Sudanese RSF militia fighters moving through a contested corridor."
        ))
        self.assertTrue(is_visual_moment(
            "The drone strike hit the convoy at four in the morning local time."
        ))
        self.assertTrue(is_visual_moment("Executives sat around a conference table."))
        self.assertTrue(is_visual_moment(
            "A technician inspected a wafer in the cleanroom."
        ))
        self.assertTrue(is_visual_moment("The president spoke from a podium."))

    def test_compacts_visual_kernel_out_of_analysis_sentence(self):
        narration = (
            "The convoy that was struck was moving toward a position that would have "
            "consolidated RSF control over a logistics corridor that Saudi Arabia's "
            "New Silk Road design routes through Saudi territory."
        )
        beats = validate_extracted_beats([], narration, limit=3)
        self.assertGreaterEqual(len(beats), 1)
        self.assertIn("convoy", beats[0].source_quote.lower())
        self.assertNotIn("consolidated", beats[0].source_quote.lower())
        self.assertLess(len(beats[0].source_quote), len(narration))
        kernel = compact_visual_quote(
            "The convoy strike moved the competition into a fourth category "
            "that gulf state internal competition has historically avoided.",
            "The convoy strike moved the competition into a fourth category "
            "that gulf state internal competition has historically avoided.",
        )
        self.assertTrue(kernel)
        self.assertIn("convoy", kernel.lower())
        self.assertNotIn("historically avoided", kernel.lower())


class PersistenceTests(unittest.TestCase):
    def test_loader_accepts_legacy_strings_and_mappings(self):
        beats = normalize_stored_beats([
            "A fisherman walks on the pier.",
            {
                "beat": "Nets dry on the pier.",
                "source_quote": "Le reti sono stese a asciugare.",
                "subject": "reti",
            },
        ])
        self.assertEqual(len(beats), 2)
        self.assertEqual(beats[0].source_quote, "A fisherman walks on the pier.")
        self.assertEqual(beats[1].subject, "reti")
        dumped = beats_as_dicts(beats)
        self.assertEqual(dumped[1]["source_quote"], "Le reti sono stese a asciugare.")
        self.assertEqual(dumped[1]["source"], "generated")

    def test_find_prompt_row_does_not_index_past_short_lists(self):
        rows = [
            {"beat": 1, "text": "first"},
            {"beat": 2, "text": "second"},
        ]
        self.assertIsNone(find_prompt_row(rows, 3))
        self.assertIsNone(find_prompt_row([], 1))
        self.assertIsNone(find_prompt_row(None, 1))
        self.assertEqual(find_prompt_row(rows, 2)["text"], "second")

    def test_find_prompt_row_uses_position_only_when_beat_field_is_missing(self):
        rows = [{"text": "unnumbered one"}, {"text": "unnumbered two"}]
        self.assertEqual(find_prompt_row(rows, 1)["text"], "unnumbered one")
        self.assertEqual(find_prompt_row(rows, 2)["text"], "unnumbered two")
        numbered = [{"beat": 1, "text": "keep"}, {"beat": 4, "text": "four"}]
        self.assertIsNone(find_prompt_row(numbered, 2))

    def test_coerce_beat_index_rejects_invalid_values(self):
        self.assertEqual(coerce_beat_index(None), 0)
        self.assertEqual(coerce_beat_index(""), 0)
        self.assertEqual(coerce_beat_index("03"), 3)
        self.assertEqual(coerce_beat_index("beat"), 0)
        self.assertEqual(coerce_beat_index(0, 1), 1)

    def test_upsert_prompt_row_replaces_matching_beat(self):
        rows = [{"beat": 1, "text": "old"}, {"beat": 3, "text": "three"}]
        updated = upsert_prompt_row(rows, {"beat": 3, "text": "new three"})
        self.assertEqual([row["text"] for row in updated], ["old", "new three"])
        appended = upsert_prompt_row(rows, {"beat": 2, "text": "two"})
        self.assertEqual([row["beat"] for row in appended], [1, 2, 3])

    def test_pending_prompt_rows_are_not_ready_but_can_render(self):
        from prompts.visual_beats import prompt_row_can_render, prompt_rows_for_render

        pending = {"beat": 3, "text": "shot", "source": "pending"}
        ungrounded = {"beat": 3, "text": "shot", "source": "ungrounded"}
        generated = {"beat": 3, "text": "shot", "source": "generated"}
        empty = {"beat": 3, "text": "", "source": "ungrounded"}
        generated_only = {"beat": 1, "generated_prompt": "paint this", "source": "ungrounded"}
        self.assertFalse(prompt_row_is_ready(pending))
        self.assertFalse(prompt_row_is_ready(ungrounded))
        self.assertTrue(prompt_row_is_ready(generated))
        self.assertTrue(prompt_row_can_render(pending))
        self.assertTrue(prompt_row_can_render(ungrounded))
        self.assertFalse(prompt_row_can_render(empty))
        self.assertTrue(prompt_row_can_render(generated_only))
        rendered = prompt_rows_for_render([ungrounded, empty, generated_only])
        self.assertEqual([row["text"] for row in rendered], ["shot", "paint this"])

    def test_ensure_prompt_rows_maps_unnumbered_rows_by_position(self):
        beats = [
            VisualBeat(beat="A fisherman walks on the pier."),
            VisualBeat(beat="Nets dry on the pier."),
        ]
        rows = [{"text": "old prompt one", "source": "generated"}]
        aligned = ensure_prompt_rows_for_beats(rows, beats, scene_id=5, model_key="schnell")
        self.assertEqual(len(aligned), 2)
        self.assertEqual(aligned[0]["text"], "old prompt one")
        self.assertEqual(aligned[0]["beat"], 1)
        self.assertEqual(aligned[1]["source"], "pending")
        self.assertEqual(aligned[1]["beat"], 2)

    def test_align_prompt_rows_keeps_matching_indexes_and_drops_extras(self):
        beats = [
            VisualBeat(beat="A fisherman walks on the pier.", source_quote="Il pescatore cammina sul molo all'alba."),
        ]
        rows = [
            {"beat": 1, "text": "old prompt one", "visual_beat": "old one"},
            {"beat": 2, "text": "old prompt two", "visual_beat": "old two"},
        ]
        aligned = align_prompt_rows_to_beats(rows, beats, scene_id=1, model_key="zimage")
        self.assertEqual(len(aligned), 1)
        self.assertEqual(aligned[0]["text"], "A fisherman walks on the pier.")
        self.assertEqual(aligned[0]["source"], "pending")
        self.assertEqual(aligned[0]["visual_beat"], "A fisherman walks on the pier.")

    def test_ensure_prompt_rows_adds_stubs_for_missing_beats(self):
        beats = [
            VisualBeat(beat="A fisherman walks on the pier.", source_quote="Il pescatore cammina sul molo all'alba."),
            VisualBeat(beat="Nets dry on the pier.", source_quote="Le reti sono stese a asciugare.", source="user_added"),
        ]
        rows = [
            {"beat": 1, "text": "cinematic fisherman prompt", "visual_beat": "old one", "source": "generated"},
        ]
        aligned = ensure_prompt_rows_for_beats(rows, beats, scene_id=1, model_key="schnell")
        self.assertEqual(len(aligned), 2)
        self.assertEqual(aligned[0]["text"], "A fisherman walks on the pier.")
        self.assertEqual(aligned[0]["source"], "pending")
        self.assertEqual(aligned[0]["visual_beat"], "A fisherman walks on the pier.")
        self.assertEqual(aligned[1]["text"], "Nets dry on the pier.")
        self.assertEqual(aligned[1]["source"], "pending")
        self.assertEqual(aligned[1]["id"], "scene_001_beat_02_schnell")

    def test_ensure_prompt_rows_updates_pending_text_when_beat_changes(self):
        beats = [VisualBeat(beat="Nets dry on the pier.", source="user_added")]
        rows = [stub_prompt_row(1, "dev", VisualBeat(beat="New visual beat", source="user_added"), 1)]
        aligned = ensure_prompt_rows_for_beats(rows, beats, scene_id=1, model_key="dev")
        self.assertEqual(aligned[0]["text"], "Nets dry on the pier.")
        self.assertEqual(aligned[0]["visual_beat"], "Nets dry on the pier.")
        self.assertEqual(aligned[0]["source"], "pending")

    def test_ensure_prompt_rows_keeps_generated_when_beat_unchanged(self):
        beats = [VisualBeat(beat="A fisherman walks on the pier.")]
        rows = [{
            "beat": 1,
            "text": "cinematic fisherman prompt",
            "visual_beat": "A fisherman walks on the pier.",
            "source": "generated",
        }]
        aligned = ensure_prompt_rows_for_beats(rows, beats, scene_id=1, model_key="schnell")
        self.assertEqual(aligned[0]["text"], "cinematic fisherman prompt")
        self.assertEqual(aligned[0]["source"], "generated")

    def test_ensure_prompt_rows_keeps_manual_prompt_text(self):
        beats = [VisualBeat(beat="Nets dry on the pier.", source="manually_edited")]
        rows = [{
            "beat": 1,
            "text": "hand-tuned prompt",
            "visual_beat": "New visual beat",
            "source": "manually_edited",
        }]
        aligned = ensure_prompt_rows_for_beats(rows, beats, scene_id=1, model_key="flux2")
        self.assertEqual(aligned[0]["text"], "hand-tuned prompt")
        self.assertEqual(aligned[0]["visual_beat"], "Nets dry on the pier.")
        self.assertEqual(aligned[0]["source"], "manually_edited")

    def test_sync_model_prompts_copies_beats_onto_every_model(self):
        beats = [
            VisualBeat(beat="A fisherman walks on the pier."),
            VisualBeat(beat="Nets dry on the pier.", source="user_added"),
        ]
        models = {
            "schnell": {
                "profile": "schnell.yaml",
                "prompts": [{"beat": 1, "text": "old schnell", "visual_beat": "old", "source": "generated"}],
                "max_prompts_per_scene": 3,
            }
        }
        synced = sync_model_prompts_to_beats(
            models, beats, scene_id=4, model_keys=("schnell", "zimage", "dev")
        )
        self.assertEqual(set(synced), {"schnell", "zimage", "dev"})
        self.assertEqual(len(synced["schnell"]["prompts"]), 2)
        self.assertEqual(synced["schnell"]["prompts"][0]["text"], "A fisherman walks on the pier.")
        self.assertEqual(synced["schnell"]["prompts"][0]["source"], "pending")
        self.assertEqual(synced["schnell"]["prompts"][1]["text"], "Nets dry on the pier.")
        self.assertEqual(len(synced["zimage"]["prompts"]), 2)
        self.assertEqual(synced["zimage"]["prompts"][0]["text"], "A fisherman walks on the pier.")
        self.assertEqual(synced["dev"]["prompts"][1]["source"], "pending")
        self.assertGreaterEqual(synced["zimage"]["max_prompts_per_scene"], 2)

    def test_extraction_messages_include_guidance(self):
        messages = build_extraction_messages(
            {"id": 1, "text": NARRATION},
            limit=3,
            extra_system="Prefer one beat per action.",
        )
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("Prefer one beat per action.", messages[0]["content"])
        self.assertIn("Il pescatore", messages[1]["content"])


class PromptGroundingTests(unittest.TestCase):
    def test_prompt_must_keep_beat_content(self):
        beat = VisualBeat(
            beat="A fisherman walks along the wooden pier at sunrise.",
            source_quote="Il pescatore cammina sul molo all'alba.",
            subject="il pescatore",
            action="cammina",
        )
        good = check_prompt(
            "A fisherman walks along a wooden pier at sunrise, cinematic light.",
            beat,
            NARRATION,
        )
        self.assertTrue(good.ok, good.summary())
        bad = check_prompt(
            "A diplomat shakes hands in a marble hall.",
            beat,
            NARRATION,
        )
        self.assertFalse(bad.ok)
        self.assertTrue(bad.extras)

    def test_flags_invented_proper_names_and_numbers(self):
        beat = VisualBeat(
            beat="A fisherman walks along the pier.",
            source_quote="Il pescatore cammina sul molo all'alba.",
        )
        result = check_prompt(
            "A diplomat walks along the pier beside a marble hall at sunrise.",
            beat,
            NARRATION,
        )
        self.assertFalse(result.ok)
        self.assertIn("diplomat", result.extras)

    def test_rejects_aspect_ratio_and_generation_metadata(self):
        beat = VisualBeat(
            beat="A fisherman walks along the pier.",
            source_quote="Il pescatore cammina sul molo all'alba.",
        )
        result = check_prompt(
            "A fisherman walks along the pier, 35mm lens, aspect ratio 16:9.",
            beat,
            NARRATION,
        )
        self.assertFalse(result.ok)
        self.assertIn("generation metadata", result.extras)

    def test_rejects_extra_people_garments_and_architecture(self):
        beat = VisualBeat(
            beat="A drone strike hits a convoy at four in the morning.",
            source_quote="The drone strike hit the convoy at four in the morning local time.",
        )
        drifted = check_prompt(
            "A senior official in a thobe stands in a marble atrium near a convoy.",
            beat,
        )
        self.assertFalse(drifted.ok)
        self.assertIn("official", drifted.extras)
        grounded = check_prompt(
            "A drone strike hits a convoy at four in the morning under hard night light.",
            beat,
        )
        self.assertTrue(grounded.ok, grounded.summary())
        metaphor = check_prompt(
            "An engraved brass lock rests on a charcoal desk under soft directional daylight.",
            VisualBeat(
                beat="Elliptic curve cryptography protects a private key.",
                source_quote="La chiave privata è un numero segreto.",
            ),
        )
        self.assertTrue(metaphor.ok, metaphor.summary())

    def test_allows_appearance_and_uniform_of_named_officer(self):
        beat = VisualBeat(
            beat=(
                "A high-ranking officer from the United Arab Emirates strides "
                "toward the exit of a modern glass-walled meeting room."
            ),
            subject="a high-ranking officer from the United Arab Emirates",
            action="strides toward the exit",
            setting="a modern glass-walled meeting room",
        )
        result = check_prompt(
            "A high-ranking officer from the United Arab Emirates, an adult "
            "Emirati man with Gulf Arab features and olive-brown complexion, "
            "wears a UAE military dress uniform and strides toward the exit of "
            "a modern glass-walled meeting room.",
            beat,
        )
        self.assertTrue(result.ok, result.summary())
        drifted = check_prompt(
            "An Emirati officer and an aide stand in a marble atrium.",
            beat,
        )
        self.assertTrue(drifted.ok, drifted.summary())


class PromptPayloadTests(unittest.TestCase):
    def test_prompt_schema_does_not_ask_for_visual_beat(self):
        self.assertEqual(list(PROMPT_ONLY_SCHEMA["properties"]), ["prompt"])
        self.assertNotIn("visual_beat", PROMPT_ONLY_SCHEMA["properties"])

    def test_user_payload_locks_the_beat(self):
        beat = VisualBeat(
            beat="A fisherman walks along the pier.",
            source_quote="Il pescatore cammina sul molo all'alba.",
            subject="il pescatore",
        )
        payload = build_prompt_user_payload({"id": 1, "text": NARRATION}, beat)
        self.assertEqual(payload["locked_visual_beat"]["beat"], beat.beat)
        self.assertNotIn("narration", payload)
        self.assertNotIn("visual_beats", payload)

    def test_project_profile_is_wrapped_as_defaults_only(self):
        wrapped = wrap_project_profile("Wear thobes in every scene.")
        self.assertIn("UNSPECIFIED WARDROBE AND ARCHITECTURE ONLY", wrapped)
        self.assertIn("Wear thobes in every scene.", wrapped)
        self.assertEqual(wrap_project_profile("  "), "")
        complete = VisualBeat(
            beat="A fisherman walks on the pier.",
            subject="il pescatore",
            setting="molo",
        )
        self.assertFalse(beat_needs_profile_defaults(complete))
        self.assertTrue(beat_needs_profile_defaults(VisualBeat(beat="A fisherman walks.")))

    def test_locked_instruction_asks_for_a_staged_scene(self):
        lower = LOCKED_BEAT_INSTRUCTION.lower()
        self.assertIn("20 to 35 words", lower)
        self.assertIn("describe only what should appear", lower)
        self.assertIn("aspect ratios", lower)
        self.assertNotIn("photograph", lower)
        self.assertNotIn("wall safe", lower)
        self.assertNotIn("saudi", lower)
        self.assertNotIn("medium-full shot", lower)

    def test_user_payload_forbids_aspect_ratio(self):
        beat = VisualBeat(beat="A fisherman walks along the pier.")
        payload = build_prompt_user_payload({"id": 1, "text": NARRATION}, beat)
        self.assertIn("aspect ratio", payload["writing_rules"].lower())
        self.assertNotIn("photograph", payload["writing_rules"].lower())
        continued = build_prompt_user_payload(
            {"id": 2, "text": NARRATION},
            beat,
            previous_scene_prompt="A brass lock on a charcoal desk.",
        )
        self.assertIn("previous_scene_prompt", continued)
        self.assertIn("consistent with the previous scene", continued["continuity"])


class PromptAssemblyTests(unittest.TestCase):
    def test_join_prompt_parts_avoids_double_periods(self):
        joined = join_prompt_parts(
            "Cinematic photograph, natural materials.",
            "A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
        )
        self.assertEqual(
            joined,
            "Cinematic photograph, natural materials. "
            "A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
        )
        self.assertNotIn("..", joined)

    def test_prompt_builder_omits_aspect_ratio(self):
        prompt = PromptBuilder(style_preset="cinematic", default_aspect_ratio="16:9").build_prompt(
            {"id": 1, "text": "A meeting of Arab leaders in a conference room."}
        )
        self.assertNotIn("Aspect ratio", prompt)
        self.assertNotIn("16:9", prompt)

    def test_template_prompt_is_style_prefix_plus_beat(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(profiles_dir, "qwen3:8b", "http://127.0.0.1:11434")
        beat = VisualBeat(
            beat="A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
            source="user_added",
        )
        prompt = service._template_prompt(
            {"id": 1, "text": NARRATION},
            {"model_key": "schnell", "style_preset": "cinematic"},
            beat,
        )
        self.assertIn("Sharp photograph", prompt)
        self.assertIn("Arab leaders", prompt)
        self.assertLess(
            prompt.lower().index("arab leaders"),
            prompt.lower().index("sharp photograph"),
        )
        self.assertIn("facing the camera", prompt.lower())
        self.assertNotIn("Cinematic photograph", prompt)
        self.assertNotIn("Aspect ratio", prompt)
        self.assertNotIn("volumetric light", prompt)
        self.assertNotIn("photographic lighting and depth", prompt.lower())
        self.assertNotIn("..", prompt)

    def test_zimage_template_uses_sharp_not_hazy_style(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(profiles_dir, "qwen3:8b", "http://127.0.0.1:11434")
        beat = VisualBeat(
            beat="A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
            source="user_added",
        )
        prompt = service._template_prompt(
            {"id": 1, "text": NARRATION},
            {"model_key": "zimage", "style_preset": "cinematic"},
            beat,
        )
        self.assertIn("Sharp photograph", prompt)
        self.assertIn("clear air", prompt)
        self.assertNotIn("photographic depth", prompt.lower())
        self.assertNotIn("motivated light", prompt.lower())
        self.assertNotIn("volumetric", prompt.lower())

    def test_dev_template_uses_sharp_not_hazy_style(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(profiles_dir, "qwen3:8b", "http://127.0.0.1:11434")
        beat = VisualBeat(
            beat="A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
            source="user_added",
        )
        prompt = service._template_prompt(
            {"id": 1, "text": NARRATION},
            {"model_key": "dev", "style_preset": "cinematic"},
            beat,
        )
        self.assertIn("Sharp photograph", prompt)
        self.assertIn("clear air", prompt)
        self.assertNotIn("spatial depth", prompt.lower())
        self.assertNotIn("Photographic scene, realistic materials", prompt)
        self.assertIn("medium-full shot", prompt.lower())

    def test_flux2_template_uses_sharp_not_hazy_style(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(profiles_dir, "qwen3:8b", "http://127.0.0.1:11434")
        beat = VisualBeat(
            beat="A meeting of Arab leaders in a conference room of the Gulf Cooperation Council.",
            source="user_added",
        )
        prompt = service._template_prompt(
            {"id": 1, "text": NARRATION},
            {"model_key": "flux2", "style_preset": "cinematic"},
            beat,
        )
        self.assertIn("Sharp photograph", prompt)
        self.assertIn("clear air", prompt)
        self.assertNotIn("Precise photographic scene", prompt)
        self.assertNotIn("motivated light", prompt.lower())
        self.assertIn("medium-full shot", prompt.lower())

    def test_system_instruction_skips_style_essay_and_complete_beats(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(
            profiles_dir,
            "qwen3:8b",
            "http://127.0.0.1:11434",
            project_profile_text="Wear thobes in every scene.",
        )
        profile = service.load_profile("schnell")
        complete = VisualBeat(
            beat="A fisherman walks on the pier.",
            subject="il pescatore",
            action="cammina",
            setting="molo",
        )
        system = service._system_instruction_for_beat(profile, complete)
        self.assertNotIn("Wear thobes", system)
        self.assertIn("20 to 35 words", system)
        self.assertIn("soft directional daylight", system.lower())
        self.assertIn("restrained neutral palette", system.lower())
        incomplete = VisualBeat(beat="A fisherman walks on the pier.")
        system2 = service._system_instruction_for_beat(profile, incomplete)
        self.assertIn("Wear thobes", system2)
        self.assertIn("soft directional daylight", system2.lower())

    def test_hidream_template_avoids_volumetric_keyword_pile(self):
        profiles_dir = os.path.join(
            os.path.dirname(__file__), "..", "config", "prompt_profiles"
        )
        service = ModelPromptService(profiles_dir, "qwen3:8b", "http://127.0.0.1:11434")
        beat = VisualBeat(beat="A meeting of Arab leaders in a conference room.")
        prompt = service._template_prompt(
            {"id": 1, "text": NARRATION},
            {"model_key": "hidream"},
            beat,
        )
        self.assertIn("Sharp photograph", prompt)
        self.assertIn("Arab leaders", prompt)
        self.assertIn("one lighting direction", prompt.lower())
        self.assertNotIn("volumetric", prompt.lower())
        self.assertNotIn("distinct faces", prompt.lower())
        self.assertNotIn("Aspect ratio", prompt)


class OllamaRuntimeTests(unittest.TestCase):
    def test_parse_model_json_strips_think_and_fences(self):
        payload = parse_model_json(
            "<think>planning</think>\n```json\n{\"visual_beats\": []}\n```"
        )
        self.assertEqual(payload, {"visual_beats": []})

    def test_parse_model_json_extracts_object_from_prose(self):
        payload = parse_model_json(
            'Here you go:\n{"visual_beats": [{"beat": "A fisherman walks."}]}\nDone.'
        )
        self.assertEqual(payload["visual_beats"][0]["beat"], "A fisherman walks.")

    def test_localhost_is_forced_onto_loopback(self):
        self.assertEqual(normalize_ollama_host("http://localhost:11434"), "http://127.0.0.1:11434")
        self.assertEqual(normalize_ollama_host("localhost"), "http://127.0.0.1:11434")
        self.assertTrue(is_loopback_host("http://localhost:11434"))
        self.assertFalse(is_loopback_host("http://192.168.1.10:11434"))

    def test_model_name_matches_tags(self):
        self.assertTrue(model_is_available(["qwen3:8b", "llama3"], "qwen3:8b"))
        self.assertTrue(model_is_available(["qwen3:8b"], "qwen3"))
        self.assertFalse(model_is_available(["llama3"], "qwen3:8b"))


class BeatFeedbackTests(unittest.TestCase):
    def test_record_correction_skips_identical_beats(self):
        beat = VisualBeat(
            beat="A fisherman walks on the pier.",
            source_quote="Il pescatore cammina sul molo all'alba.",
        )
        feedback = {"examples": []}
        self.assertFalse(record_correction(
            feedback, scene_id=1, narration=NARRATION, original=beat, corrected=beat
        ))
        self.assertEqual(feedback["examples"], [])

    def test_record_correction_stores_before_and_after(self):
        original = VisualBeat(
            beat="A diplomat shakes hands.",
            source_quote="A diplomat shakes hands.",
        )
        corrected = VisualBeat(
            beat="A fisherman walks along the pier at dawn.",
            source_quote="Il pescatore cammina sul molo all'alba.",
            subject="il pescatore",
        )
        feedback = {"examples": []}
        self.assertTrue(record_correction(
            feedback, scene_id=1, narration=NARRATION, original=original, corrected=corrected
        ))
        self.assertEqual(len(feedback["examples"]), 1)
        self.assertEqual(feedback["examples"][0]["corrected"]["beat"], corrected.beat)
        self.assertTrue(beats_differ(original, corrected))

    def test_guidance_includes_notes_and_examples(self):
        text = extract_guidance_text(
            "One beat per visual action.",
            [{
                "narration": NARRATION,
                "original": {"beat": "A diplomat.", "source_quote": "A diplomat."},
                "corrected": {
                    "beat": "A fisherman walks on the pier.",
                    "source_quote": "Il pescatore cammina sul molo all'alba.",
                },
            }],
        )
        self.assertIn("PROJECT BEAT NOTES", text)
        self.assertIn("One beat per visual action.", text)
        self.assertIn("LEARN FROM THESE USER CORRECTIONS", text)
        self.assertIn("Il pescatore", text)
        self.assertEqual(extract_guidance_text("  ", [], include_examples=False), "")
        self.assertIn("User correction", format_correction_examples([{
            "corrected": {"beat": "Nets dry.", "source_quote": "Le reti sono stese a asciugare."},
        }]))


class ProjectProfileYamlTests(unittest.TestCase):
    def test_long_profiles_are_not_overwritten_by_short_duplicates(self):
        config_dir = os.path.join(os.path.dirname(__file__), "..", "config")
        profiles = load_project_profiles(os.path.abspath(config_dir))
        middle_east = profiles["middle_east_modern"]
        self.assertIn("Fill only unspecified clothing or place", middle_east)
        self.assertIn("Never add people", middle_east)
        self.assertNotIn("Prefer one principal person", middle_east)
        software = profiles["software_delevopment"]
        self.assertNotIn("middle_east_modern", software)
        self.assertIn("PROJECT PROFILE: CORPORATE GLOBAL", profiles["corporate_global"])
        self.assertNotIn("charcoal gray suits", profiles["corporate_global"])
        self.assertIn("PROJECT PROFILE: NATURE DOCUMENTARY", profiles["nature_documentary"])
        self.assertIn("organic wilderness", profiles["nature_documentary"])
        self.assertIn("Gulf or Arab nationality", middle_east)


class VisualIdentityTests(unittest.TestCase):
    UAE_PROMPT = (
        "Cinematic photograph, natural materials, photographic depth, motivated light. "
        "A high-ranking officer from the United Arab Emirates strides toward the exit "
        "of a modern, glass-walled meeting room within the Gulf Cooperation Council. "
        "The space is illuminated by natural light, reflecting off sleek surfaces and "
        "contemporary architecture."
    )

    def test_weaves_emirati_appearance_into_uae_officer_prompt(self):
        scene = (
            "A high-ranking officer from the United Arab Emirates strides toward "
            "the exit of a modern, glass-walled meeting room."
        )
        result = apply_visual_identity(scene)
        self.assertIn("Emirati", result)
        self.assertIn("Gulf Arab", result)
        self.assertIn("olive-brown complexion", result)
        self.assertIn("United Arab Emirates, an adult Emirati", result)
        self.assertIn("strides toward the exit", result)
        self.assertIn("medium-full shot", result.lower())
        self.assertIn("face still clearly visible", result.lower())
        self.assertNotIn("receding from the camera", result.lower())

    def test_does_not_duplicate_identity_or_blocking(self):
        once = apply_visual_identity(
            "A high-ranking officer from the United Arab Emirates strides toward the exit."
        )
        twice = apply_visual_identity(once)
        self.assertEqual(once.lower().count("emirati"), twice.lower().count("emirati"))
        self.assertEqual(
            once.lower().count("medium-full shot"),
            twice.lower().count("medium-full shot"),
        )

    def test_adds_face_framing_for_named_people(self):
        scene = "A fisherman walks along the pier at dawn."
        result = apply_visual_identity(scene)
        self.assertIn("Medium-full shot", result)
        self.assertIn("face clearly visible", result.lower())
        self.assertNotIn("Emirati", result)

    def test_does_not_invent_a_person_for_saudi_military_drone(self):
        beat = (
            "A drone used by the Saudi military flying above the Sudan desert "
            "toward the Sudan Rapid Response Force military convoy."
        )
        result = apply_visual_identity(beat, beat, model_key="schnell")
        lower = result.lower()
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("gulf arab", lower)
        self.assertNotIn("clearly detailed face", lower)
        self.assertNotIn("facing the camera", lower)
        self.assertIn("drone", lower)
        self.assertIn("convoy", lower)

    def test_strips_injected_saudi_person_from_drone_prompt(self):
        wandered = (
            "A military drone in flight, its undercarriage and sensor array visible, "
            "glides low over the undulating sand dunes of the Sudan, an adult Saudi "
            "with Gulf Arab features, olive-brown complexion and a clearly detailed "
            "face, desert, facing toward a distant convoy of armored vehicles "
            "identified as the Sudan Rapid Response Force."
        )
        result = apply_visual_identity(wandered, model_key="schnell")
        lower = result.lower()
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("gulf arab", lower)
        self.assertIn("drone", lower)
        self.assertIn("convoy", lower)

    def test_schnell_person_faces_the_camera(self):
        scene = "A fisherman walks along the pier at dawn."
        result = apply_visual_identity(scene, model_key="schnell")
        self.assertIn("facing the camera", result.lower())
        self.assertNotIn("medium-full shot", result.lower())


class RenderPromptTests(unittest.TestCase):
    def test_zimage_moves_style_to_end_and_states_identity(self):
        prompt = VisualIdentityTests.UAE_PROMPT
        rendered = structure_prompt_for_model(prompt, "zimage-turbo")
        lower = rendered.lower()
        self.assertLess(lower.index("emirati"), lower.index("sharp photograph"))
        self.assertLess(lower.index("officer"), lower.index("sharp photograph"))
        self.assertIn("medium-full shot", lower)
        self.assertIn("face still clearly visible", lower)
        self.assertIn("no extra people", lower)
        self.assertIn("no watermark", lower)
        self.assertIn("sharp focus", lower)
        self.assertIn("clear air", lower)
        self.assertNotIn("receding from the camera", lower)
        self.assertNotIn("photographic depth", lower)
        self.assertNotIn("motivated light", lower)
        again = structure_prompt_for_model(rendered, "zimage-turbo")
        self.assertEqual(again.lower().count("emirati"), rendered.lower().count("emirati"))
        self.assertEqual(again.lower().count("no extra people"), 1)
        self.assertEqual(again.lower().count("sharp photograph"), 1)

    def test_schnell_gets_identity_without_turbo_constraints(self):
        prompt = VisualIdentityTests.UAE_PROMPT
        rendered = structure_prompt_for_model(prompt, "flux-schnell")
        self.assertIn("Emirati", rendered)
        self.assertIn("facing the camera", rendered.lower())
        self.assertNotIn("medium-full shot", rendered.lower())
        self.assertNotIn("No extra people, no text, no watermark, no logos.", rendered)
        self.assertNotIn("Sharp focus, clear air, crisp detail.", rendered)
        self.assertNotIn("photographic lighting and depth", rendered.lower())
        self.assertIn("Sharp photograph", rendered)

    def test_schnell_convoy_strike_is_military_trucks_not_wreckage(self):
        prompt = (
            "A drone strike hits a Sudan Rapid Response Force military convoy "
            "under dim morning light, revealing shattered vehicles and scattered "
            "equipment on a dusty desert road. Sharp photograph, clear air, "
            "simple staging."
        )
        rendered = structure_prompt_for_model(prompt, "flux-schnell")
        lower = rendered.lower()
        self.assertIn("armored military trucks", lower)
        self.assertIn("drone strike", lower)
        self.assertIn("military convoy", lower)
        self.assertNotIn("shattered", lower)
        self.assertNotIn("scattered equipment", lower)
        self.assertNotIn("race car", lower)
        again = structure_prompt_for_model(rendered, "flux-schnell")
        self.assertEqual(
            again.lower().count("armored military trucks"),
            rendered.lower().count("armored military trucks"),
        )

    def test_schnell_drone_prompt_stays_a_drone(self):
        wandered = (
            "Cinematic photograph, natural materials, photographic lighting and depth. "
            "A military drone in flight, its undercarriage and sensor array visible, "
            "glides low over the undulating sand dunes of the Sudan, an adult Saudi "
            "with Gulf Arab features, olive-brown complexion and a clearly detailed "
            "face, desert, facing toward a distant convoy of armored vehicles "
            "identified as the Sudan Rapid Response Force, their turrets and "
            "camouflage visible in the midground, with the sun casting long shadows "
            "across the terrain."
        )
        rendered = structure_prompt_for_model(wandered, "flux-schnell")
        lower = rendered.lower()
        self.assertIn("drone", lower)
        self.assertIn("convoy", lower)
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("gulf arab", lower)
        self.assertNotIn("facing the camera", lower)
        self.assertNotIn("photographic lighting and depth", lower)
        self.assertIn("sharp photograph", lower)
        self.assertRegex(rendered, r"toward a distant convoy")

    def test_dev_officer_keeps_face_framing_without_schnell_portrait(self):
        prompt = VisualIdentityTests.UAE_PROMPT
        rendered = structure_prompt_for_model(prompt, "flux-dev")
        lower = rendered.lower()
        self.assertIn("emirati", lower)
        self.assertIn("medium-full shot", lower)
        self.assertNotIn("facing the camera, medium shot", lower)
        self.assertIn("sharp photograph", lower)
        self.assertIn("crisp detail", lower)
        self.assertNotIn("spatial depth", lower)
        self.assertNotIn("photographic depth", lower)

    def test_dev_convoy_strike_is_military_trucks_not_wreckage(self):
        prompt = (
            "Photographic scene, realistic materials, directional light, spatial depth. "
            "A drone strike hits a Sudan Rapid Response Force military convoy "
            "under dim morning light, revealing shattered vehicles and scattered "
            "equipment on a dusty desert road."
        )
        rendered = structure_prompt_for_model(prompt, "flux-dev")
        lower = rendered.lower()
        self.assertIn("armored military trucks", lower)
        self.assertNotIn("shattered", lower)
        self.assertNotIn("scattered equipment", lower)
        self.assertNotIn("spatial depth", lower)
        self.assertIn("sharp photograph", lower)

    def test_dev_drone_prompt_stays_a_drone(self):
        wandered = (
            "A military drone in flight glides over the Sudan, an adult Saudi "
            "with Gulf Arab features, olive-brown complexion and a clearly detailed "
            "face, facing toward a distant convoy."
        )
        rendered = structure_prompt_for_model(wandered, "flux-dev")
        lower = rendered.lower()
        self.assertIn("drone", lower)
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("facing the camera", lower)
        self.assertRegex(rendered, r"toward a distant convoy")

    def test_flux2_officer_keeps_face_framing_without_schnell_portrait(self):
        prompt = VisualIdentityTests.UAE_PROMPT
        rendered = structure_prompt_for_model(prompt, "flux2")
        lower = rendered.lower()
        self.assertIn("emirati", lower)
        self.assertIn("medium-full shot", lower)
        self.assertNotIn("facing the camera, medium shot", lower)
        self.assertIn("sharp photograph", lower)
        self.assertIn("crisp detail", lower)
        self.assertNotIn("precise photographic scene", lower)
        self.assertNotIn("photographic depth", lower)

    def test_flux2_convoy_strike_is_military_trucks_not_wreckage(self):
        prompt = (
            "Precise photographic scene, realistic surfaces, directional light. "
            "A drone strike hits a Sudan Rapid Response Force military convoy "
            "under dim morning light, revealing shattered vehicles and scattered "
            "equipment on a dusty desert road."
        )
        rendered = structure_prompt_for_model(prompt, "flux2")
        lower = rendered.lower()
        self.assertIn("armored military trucks", lower)
        self.assertNotIn("shattered", lower)
        self.assertNotIn("scattered equipment", lower)
        self.assertNotIn("precise photographic scene", lower)
        self.assertIn("sharp photograph", lower)

    def test_flux2_drone_prompt_stays_a_drone(self):
        wandered = (
            "A military drone in flight glides over the Sudan, an adult Saudi "
            "with Gulf Arab features, olive-brown complexion and a clearly detailed "
            "face, facing toward a distant convoy."
        )
        rendered = structure_prompt_for_model(wandered, "flux2")
        lower = rendered.lower()
        self.assertIn("drone", lower)
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("facing the camera", lower)
        self.assertRegex(rendered, r"toward a distant convoy")

    def test_flux2_wall_safe_stays_in_the_wall_and_hides_not_retrieves(self):
        beat = (
            "A Saudi high officer who hides a document inside a safe in the wall."
        )
        wandered = (
            "A Saudi high officer, with a sharp, angular face and dark complexion, "
            "stands in a dimly lit corridor, reaching into a wall safe to retrieve "
            "a document. The safe is embedded in the concrete wall, and the officer's "
            "uniform is contemporary military-style. Medium-full shot, three-quarter "
            "view, face clearly visible and sharply detailed, eyes in focus, natural "
            "skin texture."
        )
        rendered = structure_prompt_for_model(wandered, "flux2")
        lower = rendered.lower()
        self.assertIn("wall", lower)
        self.assertIn("safe stays in the wall", lower)
        self.assertIn("does not hold or carry it", lower)
        self.assertNotIn("retrieve", lower)
        self.assertNotIn("medium-full shot", lower)
        self.assertNotIn("facing the camera, medium shot", lower)
        from prompts.visual_identity import apply_visual_identity
        locked = apply_visual_identity(wandered, beat, model_key="flux2")
        self.assertNotIn("retrieve", locked.lower())
        self.assertIn("safe stays in the wall", locked.lower())

    def test_abstract_metaphor_is_not_rejected_for_missing_beat_nouns(self):
        beat = VisualBeat(
            beat="A private key is a secret number known only to the owner.",
            subject="private key",
        )
        result = check_prompt(
            "An engraved brass lock sits on a charcoal desk in soft directional daylight.",
            beat,
        )
        self.assertTrue(result.ok, result.summary())

    def test_hidream_rome_softly_keeps_the_storybook_sentence(self):
        prompt = (
            "Wide view of the Tiber at dawn, Rome about 509 BC, distant figures only. "
            "A bearded king in a purple robe is a small shape on a timber porch. "
            "Pigments of parchment cream, Roman ochre, terracotta, olive green, and Tiber brown. "
            "Painterly storybook illustration in gouache and watercolour on textured paper, "
            "soft brush edges, light ink accents, low contrast, soft light, generous empty space, "
            "no text, no letters, no photorealism, no 3D render, no gore."
        )
        rendered = structure_prompt_for_model(prompt, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("painterly storybook illustration", lower)
        self.assertIn("509 bc", lower)
        self.assertIn("distant figures", lower)
        self.assertNotIn("sharp photograph", lower)
        self.assertNotIn("sharp focus, clear air", lower)
        self.assertNotIn("medium-full shot", lower)
        self.assertNotIn("natural skin texture", lower)
        self.assertNotIn("motivated light", lower)

    def test_hidream_rome_softly_keeps_a_flat_palette_ending(self):
        prompt = (
            "Wide view of the Tiber at dawn, Rome about 509 BC, distant figures only. "
            "Style: flat vector-style illustration, clean simplified shapes, simplified silhouettes, "
            "subtle paper grain texture, smooth gradient sky, limited muted palette of "
            "apricot, dusk blue, olive green and parchment, soft low-contrast lighting, "
            "calm atmosphere, generous negative space, historically accurate, "
            "cinematic 16:9 wide composition, no text, no letters, no watermark, "
            "no photorealism, no 3D render, no gore."
        )
        rendered = structure_prompt_for_model(prompt, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("flat vector-style illustration", lower)
        self.assertIn("apricot, dusk blue, olive green and parchment", lower)
        self.assertIn("cinematic 16:9", lower)
        self.assertIn("509 bc", lower)
        self.assertNotIn("sharp photograph", lower)
        self.assertNotIn("gouache", lower)
        self.assertNotIn("medium-full shot", lower)

    def test_hidream_officer_keeps_face_framing_without_schnell_portrait(self):
        prompt = VisualIdentityTests.UAE_PROMPT
        rendered = structure_prompt_for_model(prompt, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("emirati", lower)
        self.assertIn("medium-full shot", lower)
        self.assertNotIn("facing the camera, medium shot", lower)
        self.assertIn("sharp photograph", lower)
        self.assertIn("one lighting direction", lower)
        self.assertNotIn("distinct faces", lower)
        self.assertNotIn("photographic depth", lower)

    def test_hidream_convoy_strike_is_military_trucks_not_wreckage(self):
        prompt = (
            "Clear photograph, distinct faces, natural materials, directional room light. "
            "A drone strike hits a Sudan Rapid Response Force military convoy "
            "under dim morning light, revealing shattered vehicles and scattered "
            "equipment on a dusty desert road."
        )
        rendered = structure_prompt_for_model(prompt, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("armored military trucks", lower)
        self.assertNotIn("shattered", lower)
        self.assertNotIn("scattered equipment", lower)
        self.assertNotIn("distinct faces", lower)
        self.assertIn("sharp photograph", lower)

    def test_hidream_drone_prompt_stays_a_drone(self):
        wandered = (
            "A military drone in flight glides over the Sudan, an adult Saudi "
            "with Gulf Arab features, olive-brown complexion and a clearly detailed "
            "face, facing toward a distant convoy."
        )
        rendered = structure_prompt_for_model(wandered, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("drone", lower)
        self.assertNotIn("adult saudi", lower)
        self.assertNotIn("facing the camera", lower)
        self.assertRegex(rendered, r"toward a distant convoy")

    def test_hidream_wall_safe_stays_in_the_wall_and_hides_not_retrieves(self):
        wandered = (
            "A Saudi high officer stands in a corridor, reaching into a wall safe "
            "to retrieve a document. Medium-full shot, three-quarter view, face "
            "clearly visible and sharply detailed, eyes in focus, natural skin texture."
        )
        rendered = structure_prompt_for_model(wandered, "hidream-dev")
        lower = rendered.lower()
        self.assertIn("safe stays in the wall", lower)
        self.assertNotIn("retrieve", lower)
        self.assertNotIn("medium-full shot", lower)


class VisualStyleWiringTests(unittest.TestCase):
    PROFILES = os.path.join(os.path.dirname(__file__), "..", "config", "prompt_profiles")
    BEAT = VisualBeat(
        beat="A private key is a secret number known only to the owner.",
        subject="private key",
        setting="studio",
    )

    def _service(self, style_key: str) -> ModelPromptService:
        return ModelPromptService(
            self.PROFILES,
            "qwen3:8b",
            "http://127.0.0.1:11434",
            visual_style_key=style_key,
        )

    def test_system_prompt_includes_visual_style_instruction(self):
        beat = VisualBeat(
            beat="A fisherman walks on the pier.",
            subject="il pescatore",
            setting="molo",
        )
        for style_key in ("mazzoni_editorial", "cinematic", "rome_softly"):
            service = self._service(style_key)
            profile = service.load_profile("schnell")
            system = service._system_instruction_for_beat(profile, beat)
            instruction = visual_style_instruction(style_key, "schnell")
            self.assertTrue(instruction)
            self.assertIn(instruction, system)

    def test_rome_softly_preset_is_unchanged(self):
        service = self._service("rome_softly")
        profile = service.load_profile("schnell")
        beat = VisualBeat(beat="A fisherman walks on the pier.")
        system = service._system_instruction_for_beat(profile, beat)
        self.assertIn("flat vector-style illustration", system)
        self.assertIn("Do not write photograph", system)
        prompt = service._finalize_prompt(
            "A fisherman walks along a wooden pier at dawn.",
            beat,
            visual_style_prompt_anchor("rome_softly", "schnell"),
            "schnell",
        )
        self.assertTrue(prompt.endswith(ROME_SOFTLY_STYLE_SENTENCE))
        rendered = structure_prompt_for_model(prompt, "flux-schnell")
        self.assertIn("flat vector-style illustration", rendered.lower())
        self.assertNotIn("sharp photograph", rendered.lower())

    def test_mazzoni_editorial_stays_locked_across_models(self):
        anchors = {
            visual_style_prompt_anchor("mazzoni_editorial", key)
            for key in ("schnell", "zimage", "dev", "hidream", "flux2")
        }
        self.assertEqual(len(anchors), 1)
        writers = {
            visual_style_instruction("mazzoni_editorial", key)
            for key in ("schnell", "zimage", "dev", "hidream", "flux2")
        }
        self.assertEqual(len(writers), 1)
        service = self._service("mazzoni_editorial")
        prompt = service._template_prompt(
            {"id": 1, "text": self.BEAT.beat},
            {"model_key": "schnell"},
            self.BEAT,
        )
        self.assertIn("muted slate-blue, charcoal, and warm amber", prompt.lower())
        rendered = structure_prompt_for_model(prompt, "flux-schnell")
        self.assertIn("muted slate-blue, charcoal, and warm amber", rendered.lower())
        self.assertNotIn("sharp photograph", rendered.lower())

    def test_ungrounded_fallback_keeps_the_style_anchor(self):
        service = self._service("mazzoni_editorial")
        profile = service.load_profile("schnell")
        with patch.object(
            service,
            "_chat_prompt",
            side_effect=["", ""],
        ):
            prompt, source, error = service._generate_prompt_for_beat(
                {"id": 1, "text": self.BEAT.beat},
                profile,
                self.BEAT,
            )
        self.assertEqual(source, "ungrounded")
        self.assertTrue(error)
        self.assertIn("muted slate-blue, charcoal, and warm amber", prompt.lower())
        self.assertIn("private key", prompt.lower())

    def test_generate_for_beats_passes_previous_scene_prompt(self):
        service = self._service("cinematic")
        seen = []

        def fake_row(scene, model_key, visual_beat, beat_index, previous_scene_prompt=""):
            seen.append(previous_scene_prompt)
            return {
                "id": f"row_{beat_index}",
                "beat": beat_index,
                "text": f"Scene {beat_index} prompt.",
                "source": "generated",
            }

        with patch.object(service, "prompt_row_for_beat", side_effect=fake_row):
            rows = service.generate_for_beats(
                {"id": 2, "text": "Two beats."},
                "schnell",
                [
                    VisualBeat(beat="First locked beat."),
                    VisualBeat(beat="Second locked beat."),
                ],
                previous_scene_prompt="Earlier scene prompt.",
            )
        self.assertEqual(len(rows), 2)
        self.assertEqual(seen[0], "Earlier scene prompt.")
        self.assertEqual(seen[1], "Scene 1 prompt.")


class OpenAICompatibleRuntimeTests(unittest.TestCase):
    def test_ollama_host_is_not_treated_as_openai(self):
        self.assertFalse(is_openai_compatible_host("http://127.0.0.1:11434"))
        self.assertFalse(is_openai_compatible_host("http://localhost:11434"))
        self.assertEqual(
            normalize_ollama_host("http://localhost:11434"),
            "http://127.0.0.1:11434",
        )

    def test_v1_and_8080_hosts_are_openai_compatible(self):
        self.assertTrue(is_openai_compatible_host("http://127.0.0.1:8080"))
        self.assertTrue(is_openai_compatible_host("http://127.0.0.1:8080/v1"))
        self.assertEqual(
            openai_compatible_base("http://127.0.0.1:8080"),
            "http://127.0.0.1:8080/v1",
        )
        self.assertEqual(
            openai_compatible_base("http://127.0.0.1:8080/v1"),
            "http://127.0.0.1:8080/v1",
        )

    def test_ensure_ready_uses_v1_models_for_openai_hosts(self):
        listed = {"data": [{"id": "qwen3:8b"}]}
        with patch("prompts.ollama_runtime._http_json", return_value=listed) as http_json:
            names = __import__(
                "prompts.ollama_runtime", fromlist=["ensure_ollama_ready"]
            ).ensure_ollama_ready("http://127.0.0.1:8080", "qwen3:8b")
        self.assertEqual(names, ["qwen3:8b"])
        http_json.assert_called_once()
        self.assertIn("/v1/models", http_json.call_args[0][0])

    def test_chat_json_object_posts_to_v1_chat_completions(self):
        response = {
            "choices": [
                {"message": {"content": '{"prompt": "A brass lock on a charcoal desk."}'}}
            ]
        }
        with patch("prompts.ollama_runtime._http_json", return_value=response) as http_json:
            payload = __import__(
                "prompts.ollama_runtime", fromlist=["chat_json_object"]
            ).chat_json_object(
                host="http://127.0.0.1:8080/v1",
                model="qwen3:8b",
                messages=[{"role": "user", "content": "Write a prompt."}],
            )
        self.assertEqual(payload["prompt"], "A brass lock on a charcoal desk.")
        url = http_json.call_args[0][0]
        body = http_json.call_args[0][1]
        self.assertTrue(url.endswith("/v1/chat/completions"))
        self.assertEqual(body["model"], "qwen3:8b")

    def test_ollama_chat_still_uses_the_ollama_client(self):
        class FakeClient:
            def chat(self, **kwargs):
                return {"message": {"content": '{"prompt": "A fisherman on the pier."}'}}

        with patch("prompts.ollama_runtime.make_ollama_client", return_value=FakeClient()):
            payload = __import__(
                "prompts.ollama_runtime", fromlist=["chat_json_object"]
            ).chat_json_object(
                host="http://127.0.0.1:11434",
                model="qwen3:8b",
                messages=[{"role": "user", "content": "Write a prompt."}],
            )
        self.assertEqual(payload["prompt"], "A fisherman on the pier.")


if __name__ == "__main__":
    unittest.main()
