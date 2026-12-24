"""frontend.py - text normalization shared by TRAINING transcripts and INFERENCE text.

The VoxCPM2 worker imports this file. Its script directory is narration/,
which has no frontend.py, and PYTHONPATH is D:\\voice\\VoxCPM\\src then
D:\\voice\\scripts. This is the first frontend.py on that path.

Italian numbers are spoken from the digits, never from a Python float.
num2words(1.6, lang="it") drops trailing zeros, and a float is the wrong
carrier for "1,50" or a leading zero in "1,05".

Needs: pip install num2words
"""
import json
import re
from pathlib import Path

from num2words import num2words

GLOSSARY_PATH = Path(__file__).with_name("pronunciation_glossary.json")

# Spoken Italian for news acronyms. The Voice tab opens this file so a
# foreign name can be added once and used in every paragraph.
SEED_GLOSSARY = {
    "BCE": "bi-ci-è",
    "BTP": "bi-ti-pi",
    "UE": "u-e",
    "PIL": "pil",
    "S&P 500": "esse-pi cinquecento",
    "CFDT": "ci-effe-di-ti",
    "CFTC": "ci-effe-ti-ci",
    "MEDEF": "medef",
    "A1": "a uno",
}

# Vowels stay lowercase so the clone says the Italian vowel.
# Consonants use the Italian letter name ("G" -> "gi", not English "jee").
_LETTER = {
    "A": "a", "B": "bi", "C": "ci", "D": "di", "E": "e", "F": "effe",
    "G": "gi", "H": "acca", "I": "i", "J": "i lunga", "K": "kappa",
    "L": "elle", "M": "emme", "N": "enne", "O": "o", "P": "pi", "Q": "cu",
    "R": "erre", "S": "esse", "T": "ti", "U": "u", "V": "vu",
    "W": "doppia vu", "X": "ics", "Y": "ipsilon", "Z": "zeta",
}

_NUM = r"\d[\d.,]*"
_SCALE = r"miliardi|milioni"


def glossary_path():
    return GLOSSARY_PATH


def ensure_glossary(path=None):
    """Write the seed file if it is not there yet. Never overwrite an edit."""
    target = Path(path) if path else GLOSSARY_PATH
    if not target.is_file():
        target.write_text(
            json.dumps(SEED_GLOSSARY, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return target


def load_glossary(path=None):
    target = ensure_glossary(path)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Pronunciation glossary is not valid JSON: {target} ({exc})"
        ) from exc
    if not isinstance(data, dict):
        raise ValueError(f"Pronunciation glossary must be a JSON object: {target}")
    table = {}
    for key, value in data.items():
        if key is None or value is None:
            continue
        spoken = str(value).strip()
        token = str(key)
        if token and spoken:
            table[token] = spoken
    return table


def apply_glossary(text, table=None):
    """Case-sensitive, longest key first, on whole tokens. Runs before numbers."""
    if table is None:
        table = load_glossary()
    keys = sorted((key for key in table if key), key=len, reverse=True)
    if not keys:
        return text
    pattern = "|".join(
        r"(?<!\w)" + re.escape(key) + r"(?!\w)" for key in keys
    )

    def _replace(match):
        return table[match.group(0)]

    return re.sub(pattern, _replace, text)


def _core_tail(token):
    """A match of digits may swallow a sentence-final '.' or ','."""
    core = token.rstrip(".,")
    return core, token[len(core):]


def _split_it(core):
    """Italian thousands are '.', the decimal comma stays a string."""
    raw = core.replace(".", "")
    if "," in raw:
        whole, frac = raw.split(",", 1)
        digits = "".join(ch for ch in frac if ch.isdigit())
        return int(whole or "0"), digits
    digits = "".join(ch for ch in raw if ch.isdigit())
    return int(digits or "0"), ""


def _it_int(value):
    """Spell an integer, with spaces inside long fused compounds."""
    word = num2words(int(value), lang="it")
    word = re.sub(r"(mille|mila)(?=[a-zàèéìòù])", r"\1 ", word)
    word = re.sub(r"(cento)(?=(?!tt)[a-zàèéìòù])", r"\1 ", word)
    return word


def _frac_words(frac):
    """Leading zeros stay 'zero'. The rest is one Italian number, not a float."""
    index = 0
    parts = []
    while index < len(frac) and frac[index] == "0":
        parts.append("zero")
        index += 1
    rest = frac[index:]
    if rest:
        parts.append(_it_int(rest))
    return " ".join(parts) if parts else "zero"


def _it_number(core):
    whole, frac = _split_it(core)
    spoken = _it_int(whole)
    if frac:
        spoken += " virgola " + _frac_words(frac)
    return spoken


def _major(whole, kind):
    whole = int(whole)
    if kind == "euro":
        if whole == 1:
            return "un euro"
        return _it_int(whole) + " euro"
    if whole == 1:
        return "un dollaro"
    return _it_int(whole) + " dollari"


def _cents(frac):
    if len(frac) == 1:
        return int(frac) * 10
    return int(frac or "0")


def _money(core, kind):
    whole, frac = _split_it(core)
    # A scale amount (handled earlier) uses virgola. A plain price is cents.
    # More than two decimal places is not a cent amount.
    if len(frac) > 2:
        unit = "euro" if kind == "euro" else ("dollaro" if whole == 1 else "dollari")
        return _it_number(core) + " " + unit
    if not frac or int(frac) == 0:
        return _major(whole, kind)
    cents = _cents(frac)
    if cents <= 0:
        return _major(whole, kind)
    cent_words = "un" if cents == 1 else _it_int(cents)
    if kind == "euro":
        return _major(whole, kind) + " e " + cent_words
    unit = "centesimo" if cents == 1 else "centesimi"
    return _major(whole, kind) + " e " + cent_words + " " + unit


def _scaled(core, scale, kind):
    unit = "euro" if kind == "euro" else "dollari"
    return _it_number(core) + " " + scale + " di " + unit


def _with_tail(token, spoken):
    _core, tail = _core_tail(token)
    return spoken + tail


def _ordinal(match):
    word = num2words(int(match.group(1)), lang="it", to="ordinal")
    if match.group(2) == "ª" and word.endswith("o"):
        return word[:-1] + "a"
    return word


def _road(match):
    letters = " ".join(_LETTER[ch] for ch in match.group(1))
    return letters + " " + _it_int(match.group(2))


def _alnum(match):
    return _it_int(match.group(1)) + "-" + _LETTER[match.group(2)]


def _collapse_punctuation(text):
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r",\s*,", ",", text)
        text = re.sub(r",\s*\.", ".", text)
        text = re.sub(r",\s*;", ";", text)
        text = re.sub(r"\.\s*,", ".", text)
        text = re.sub(r";\s*,", ";", text)
    return text


def _time_it(match):
    hour = int(match.group(1))
    minute = int(match.group(2))
    spoken = _it_int(hour)
    if minute:
        spoken += " e " + _it_int(minute)
    return spoken


def _sub_number(pattern, repl, text):
    def _call(match):
        token = match.group(1)
        core, _tail = _core_tail(token)
        return _with_tail(token, repl(core, match))

    return re.sub(pattern, _call, text)


def _normalize_it(text, glossary=None):
    t = "" if text is None else str(text)
    t = apply_glossary(t, glossary)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time_it, t)
    # Scale before a bare price, so "€28,4 miliardi" is not read as cents.
    t = _sub_number(
        r"€\s*(" + _NUM + r")\s*(" + _SCALE + r")",
        lambda core, m: _scaled(core, m.group(2), "euro"),
        t,
    )
    t = _sub_number(
        r"\$\s*(" + _NUM + r")\s*(" + _SCALE + r")",
        lambda core, m: _scaled(core, m.group(2), "dollaro"),
        t,
    )
    t = _sub_number(
        r"(" + _NUM + r")\s*(" + _SCALE + r")\s*€",
        lambda core, m: _scaled(core, m.group(2), "euro"),
        t,
    )
    t = _sub_number(
        r"(" + _NUM + r")\s*(" + _SCALE + r")\s*\$",
        lambda core, m: _scaled(core, m.group(2), "dollaro"),
        t,
    )
    t = _sub_number(r"€\s*(" + _NUM + r")", lambda core, m: _money(core, "euro"), t)
    t = _sub_number(r"\$\s*(" + _NUM + r")", lambda core, m: _money(core, "dollaro"), t)
    t = _sub_number(r"(" + _NUM + r")\s*€", lambda core, m: _money(core, "euro"), t)
    t = _sub_number(r"(" + _NUM + r")\s*\$", lambda core, m: _money(core, "dollaro"), t)
    t = _sub_number(
        r"(" + _NUM + r")\s*%",
        lambda core, m: _it_number(core) + " per cento",
        t,
    )
    t = re.sub(r"\b(\d+)\s*([°ºª])", _ordinal, t)
    t = re.sub(r"\b([A-Z]{1,2})(\d{1,3})\b", _road, t)
    t = re.sub(r"\b(\d{1,3})([A-Z])\b", _alnum, t)
    t = re.sub(
        r"\d[\d.,]*",
        lambda m: _with_tail(m.group(0), _it_number(_core_tail(m.group(0))[0])),
        t,
    )
    # Parentheses are read as style instructions. Unwrap, then drop the double mark.
    t = re.sub(r"\s*\(([^)]*)\)", r", \1,", t)
    t = t.replace("«", '"').replace("»", '"')
    t = t.replace(";", ",")
    t = _collapse_punctuation(t)
    return re.sub(r"\s+", " ", t).strip()


def _parse(s, lang):
    # English: 1,250.5. Italian no longer uses this path.
    if lang == "it":
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s) if "." in s else int(s)


def _say(s, lang):
    core = s.rstrip(".,")
    return num2words(_parse(core, lang), lang=lang) + s[len(core):]


def _say_unit(s, lang, unit):
    core = s.rstrip(".,")
    return num2words(_parse(core, lang), lang=lang) + " " + unit + s[len(core):]


def _normalize_en(text):
    lang = "en"
    t = text
    def _time(m):
        h, mi = int(m.group(1)), int(m.group(2))
        return num2words(h, lang="en") + (" o'clock" if mi == 0 else " " + ("oh " if mi < 10 else "") + num2words(mi, lang="en"))
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time, t)
    unit = r"(miliardi|milioni|billion|million)"
    t = re.sub(r"€\s*(\d[\d.,]*)\s*" + unit,
               lambda m: _say_unit(m.group(1), lang, m.group(2) + " euros"), t)
    t = re.sub(r"€\s*(\d[\d.,]*)", lambda m: _say_unit(m.group(1), lang, "euros"), t)
    t = re.sub(r"(\d[\d.,]*)\s*€", lambda m: _say_unit(m.group(1), lang, "euros"), t)
    t = re.sub(r"(\d[\d.,]*)\s*%", lambda m: _say_unit(m.group(1), lang, "percent"), t)
    t = re.sub(r"\b([A-Z]{1,2})(\d{1,3})\b", r"\1 \2", t)
    months = "January|February|March|April|May|June|July|August|September|October|November|December"
    t = re.sub(r"\b(" + months + r")\s+(\d{1,2})\b", lambda m: m.group(1) + " " + num2words(int(m.group(2)), to="ordinal"), t)
    t = re.sub(r"\b(19\d\d|20\d\d)\b", lambda m: num2words(int(m.group(1)), to="year"), t)
    t = re.sub(r"\d[\d.,]*", lambda m: _say(m.group(0), lang), t)
    t = re.sub(r"\s*\(([^)]*)\)", r", \1,", t)
    t = t.replace("«", '"').replace("»", '"')
    t = t.replace(";", ",")
    t = _collapse_punctuation(t)
    return re.sub(r"\s+", " ", t).strip()


def normalize(text, lang="it", glossary=None):
    if lang == "it":
        return _normalize_it(text, glossary)
    return _normalize_en(text)


if __name__ == "__main__":
    print(normalize("Il PIL è cresciuto dello 0,3% e lo spread è a 78 punti. Alle 10:30, 2,7 miliardi, 1.250 euro, dal 1° gennaio 2027.", "it"))
    print(normalize("GDP rose 0.3% and the deal is worth €28.4 billion, signed on December 9, 2026 at 10:30.", "en"))
