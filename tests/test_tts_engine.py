import unittest

from narration.tts_engine import (
    EDGE_TTS_VOICES,
    narration_voice_choices,
    preview_text_for_voice,
    voice_locale,
)
from narration.voxcpm_voice import PREVIEW_TEXT, VOICE_ID


class EdgeTtsVoiceCatalogueTests(unittest.TestCase):
    def test_catalogue_includes_us_and_uk_voices(self):
        short_names = [name for _label, name, _gender in EDGE_TTS_VOICES]
        self.assertIn("it-IT-DiegoNeural", short_names)
        self.assertIn("en-US-AndrewNeural", short_names)
        self.assertIn("en-US-JennyNeural", short_names)
        self.assertIn("en-GB-RyanNeural", short_names)
        self.assertIn("en-GB-LibbyNeural", short_names)

    def test_voice_locale_from_short_name(self):
        self.assertEqual(voice_locale("en-US-AndrewNeural"), "en-US")
        self.assertEqual(voice_locale("en-GB-RyanNeural"), "en-GB")
        self.assertEqual(voice_locale("it-IT-DiegoNeural"), "it-IT")
        self.assertEqual(voice_locale(""), "it-IT")

    def test_preview_text_matches_voice_language(self):
        italian = preview_text_for_voice("it-IT-DiegoNeural")
        us = preview_text_for_voice("en-US-AvaNeural")
        uk = preview_text_for_voice("en-GB-SoniaNeural")
        self.assertIn("Ciao", italian)
        self.assertTrue(us.startswith("Hello"))
        self.assertEqual(us, uk)

    def test_italian_clone_is_the_first_narration_voice(self):
        label, voice_id, gender = narration_voice_choices()[0]
        self.assertEqual(voice_id, VOICE_ID)
        self.assertEqual(gender, "Male")
        self.assertIn("VoxCPM2", label)
        self.assertEqual(voice_locale(VOICE_ID), "it-IT")
        self.assertEqual(preview_text_for_voice(VOICE_ID), PREVIEW_TEXT)
        self.assertIn("voce", PREVIEW_TEXT)


if __name__ == "__main__":
    unittest.main()
