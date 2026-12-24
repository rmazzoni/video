"""Italian number spelling and the pronunciation glossary.

The worker imports D:\\voice\\scripts\\frontend.py (narration/ and
D:\\voice\\VoxCPM\\src have no frontend.py). Pytest is not installed in
the VID environment. These TestCase classes run with unittest, and pytest
collects them too.
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

_VOICE_SITE = Path(r"D:\voice\venv\Lib\site-packages")
_FRONTEND = Path(r"D:\voice\scripts\frontend.py")
_MIRROR = Path(r"D:\VID\src\migrate\voice_clone_scripts\frontend.py")


def _load_frontend():
    inserted = str(_VOICE_SITE)
    sys.path.insert(0, inserted)
    try:
        spec = importlib.util.spec_from_file_location("vox_frontend", _FRONTEND)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(inserted)
    return module


class ItalianNormalizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fe = _load_frontend()

    def norm(self, text, glossary=None):
        if glossary is None:
            glossary = {}
        return self.fe.normalize(text, "it", glossary)

    def test_worker_frontend_is_the_voice_scripts_copy(self):
        self.assertTrue(_FRONTEND.is_file())
        self.assertEqual(_FRONTEND.resolve(), Path(self.fe.__file__).resolve())
        self.assertEqual(_FRONTEND.read_text(encoding="utf-8"), _MIRROR.read_text(encoding="utf-8"))

    def test_decimals_say_virgola_and_keep_a_leading_zero(self):
        self.assertEqual(self.norm("1,6%"), "uno virgola sei per cento")
        self.assertEqual(self.norm("0,3%"), "zero virgola tre per cento")
        self.assertEqual(self.norm("1,05"), "uno virgola zero cinque")
        self.assertEqual(self.norm("1,6 milioni"), "uno virgola sei milioni")

    def test_currency_keeps_cents_and_puts_the_unit_after_a_scale(self):
        self.assertEqual(self.norm("€1,50"), "un euro e cinquanta")
        self.assertEqual(self.norm("1,50 €"), "un euro e cinquanta")
        self.assertEqual(
            self.norm("€28,4 miliardi"),
            "ventotto virgola quattro miliardi di euro",
        )
        self.assertEqual(self.norm("$1,09"), "un dollaro e nove centesimi")

    def test_ordinals_roads_and_no_punto_in_numbers(self):
        samples = (
            "1,6%",
            "0,3%",
            "1,05",
            "1,6 milioni",
            "€1,50",
            "1,50 €",
            "€28,4 miliardi",
            "$1,09",
            "1° dicembre 2026",
            "2°",
            "3°",
            "1ª",
            "1º",
            "A1",
            "A14",
            "5G",
        )
        self.assertEqual(self.norm("1° dicembre 2026"), "primo dicembre duemila ventisei")
        self.assertEqual(self.fe._it_int(2026), "duemila ventisei")
        self.assertEqual(self.fe._it_int(1999), "mille novecento novantanove")
        self.assertEqual(self.fe._it_int(1250), "mille duecento cinquanta")
        self.assertEqual(self.fe._it_int(180), "centottanta")
        self.assertEqual(self.norm("1.250"), "mille duecento cinquanta")
        self.assertEqual(self.norm("200.500"), "duecento mila cinquecento")
        self.assertEqual(self.norm("2°"), "secondo")
        self.assertEqual(self.norm("3°"), "terzo")
        self.assertEqual(self.norm("1ª"), "prima")
        self.assertEqual(self.norm("1º"), "primo")
        self.assertEqual(self.norm("A1"), "a uno")
        self.assertEqual(self.norm("A14"), "a quattordici")
        self.assertEqual(self.norm("5G"), "cinque-gi")
        for sample in samples:
            spoken = self.norm(sample)
            self.assertNotRegex(spoken, r"\bpunto\b")

    def test_italian_numbers_are_never_passed_as_floats(self):
        real = self.fe.num2words
        seen = []

        def guard(value, *args, **kwargs):
            self.assertNotIsInstance(value, float)
            seen.append(value)
            return real(value, *args, **kwargs)

        self.fe.num2words = guard
        try:
            spoken = self.fe.normalize(
                "€1,50 e 1,05% il 1° su A14 in 5G.",
                "it",
                glossary={},
            )
        finally:
            self.fe.num2words = real
        self.assertTrue(seen)
        self.assertNotRegex(spoken, r"\bpunto\b")

    def test_parentheses_collapse_the_extra_comma(self):
        spoken = self.norm("(come il MEDEF), hanno", {"MEDEF": "medef"})
        self.assertEqual(spoken, ", come il medef, hanno")
        self.assertNotIn(",,", spoken)
        self.assertEqual(self.norm("Vede (nota) ; poi."), "Vede, nota, poi.")
        self.assertNotIn(";", self.norm("Vede (nota) ; poi."))
        self.assertEqual(self.norm("Fine (nota)."), "Fine, nota.")

    def test_a_real_punto_in_the_sentence_stays(self):
        self.assertEqual(self.norm("Un punto fermo."), "Un punto fermo.")

    def test_seed_glossary_and_longest_key_first(self):
        seed = self.fe.SEED_GLOSSARY
        self.assertEqual(seed["BCE"], "bi-ci-è")
        self.assertEqual(seed["BTP"], "bi-ti-pi")
        self.assertEqual(seed["UE"], "u-e")
        self.assertEqual(seed["PIL"], "pil")
        self.assertEqual(seed["S&P 500"], "esse-pi cinquecento")
        self.assertEqual(seed["CFDT"], "ci-effe-di-ti")
        self.assertEqual(seed["CFTC"], "ci-effe-ti-ci")
        self.assertEqual(seed["MEDEF"], "medef")
        self.assertEqual(seed["A1"], "a uno")
        spoken = self.fe.normalize("Lo spread BTP e la BCE, S&P 500.", "it", seed)
        self.assertIn("bi-ti-pi", spoken)
        self.assertIn("bi-ci-è", spoken)
        self.assertIn("esse-pi cinquecento", spoken)
        self.assertNotIn("500", spoken)
        longer = {"S&P": "short", "S&P 500": "esse-pi cinquecento"}
        self.assertEqual(self.norm("S&P 500", longer), "esse-pi cinquecento")
        self.assertEqual(self.norm("BCEL", {"BCE": "bi-ci-è"}), "BCEL")
        self.assertEqual(self.norm("bce", {"BCE": "bi-ci-è"}), "bce")

    def test_foreign_names_are_replaced_before_numbers(self):
        table = {
            "Sébastien Lecornu": "Sebastièn Lecornù",
            "Sree Iyer": "Sri Aier",
            "Force Ouvrière": "Fors Uvrièr",
        }
        spoken = self.norm(
            "Sébastien Lecornu, Sree Iyer e Force Ouvrière.",
            table,
        )
        self.assertEqual(
            spoken,
            "Sebastièn Lecornù, Sri Aier e Fors Uvrièr.",
        )

    def test_glossary_file_is_read_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pronunciation_glossary.json"
            path.write_text(
                json.dumps({"BCE": "bi-ci-è", "Sree Iyer": "Sri Aier"}, ensure_ascii=False),
                encoding="utf-8",
            )
            original = self.fe.GLOSSARY_PATH
            self.fe.GLOSSARY_PATH = path
            try:
                self.assertEqual(self.fe.normalize("La BCE."), "La bi-ci-è.")
                self.assertEqual(self.fe.normalize("Sree Iyer."), "Sri Aier.")
                self.fe.ensure_glossary(path)
                saved = json.loads(path.read_text(encoding="utf-8"))
            finally:
                self.fe.GLOSSARY_PATH = original
        self.assertEqual(saved["Sree Iyer"], "Sri Aier")
        live = json.loads(Path(self.fe.glossary_path()).read_text(encoding="utf-8"))
        for key, value in self.fe.SEED_GLOSSARY.items():
            self.assertEqual(live[key], value)


if __name__ == "__main__":
    unittest.main()
