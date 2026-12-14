"""frontend.py - text normalization shared by TRAINING transcripts and INFERENCE text.
Rule: the model must see numbers/dates/symbols in the same spoken form at training and at synthesis time.
Needs: pip install num2words
Untested on Roberto's machine. Check every output line by eye before using it for training.
"""
import re
from num2words import num2words

def _parse(s, lang):
    # Italian: 1.250,5  -> thousands '.', decimal ','   English: 1,250.5
    if lang == "it":
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    return float(s) if "." in s else int(s)

def _say(s, lang):
    core = s.rstrip(".,")                      # keep a sentence-final '.' or ',' that the regex swallowed
    return num2words(_parse(core, lang), lang=lang) + s[len(core):]

def _say_unit(s, lang, unit):
    core = s.rstrip(".,")
    return num2words(_parse(core, lang), lang=lang) + " " + unit + s[len(core):]

def normalize(text, lang="it"):
    t = text
    # times 10:30 / 18:45
    def _time(m):
        h, mi = int(m.group(1)), int(m.group(2))
        if lang == "it":
            return num2words(h, lang="it") + ("" if mi == 0 else " e " + num2words(mi, lang="it"))
        return num2words(h, lang="en") + (" o'clock" if mi == 0 else " " + ("oh " if mi < 10 else "") + num2words(mi, lang="en"))
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b", _time, t)
    # euro amounts: "€28,4 miliardi" -> "28,4 miliardi di euro"
    unit = r"(miliardi|milioni|billion|million)"
    t = re.sub(r"€\s*(\d[\d.,]*)\s*" + unit,
               lambda m: _say_unit(m.group(1), lang, m.group(2) + (" di euro" if lang == "it" else " euros")), t)
    t = re.sub(r"€\s*(\d[\d.,]*)", lambda m: _say_unit(m.group(1), lang, "euro" if lang == "it" else "euros"), t)
    t = re.sub(r"(\d[\d.,]*)\s*€", lambda m: _say_unit(m.group(1), lang, "euro" if lang == "it" else "euros"), t)
    # percent
    t = re.sub(r"(\d[\d.,]*)\s*%", lambda m: _say_unit(m.group(1), lang, "per cento" if lang == "it" else "percent"), t)
    # road codes: A1 -> "A 1"
    t = re.sub(r"\b([A-Z]{1,2})(\d{1,3})\b", r"\1 \2", t)
    # 1° (Italian "primo")
    t = re.sub(r"\b1°", "primo", t)
    # English: day of month after a month name -> ordinal ("December ninth")
    if lang == "en":
        months = "January|February|March|April|May|June|July|August|September|October|November|December"
        t = re.sub(r"\b(" + months + r")\s+(\d{1,2})\b", lambda m: m.group(1) + " " + num2words(int(m.group(2)), to="ordinal"), t)
    # English years 1900-2099 -> "twenty twenty-six"
    if lang == "en":
        t = re.sub(r"\b(19\d\d|20\d\d)\b", lambda m: num2words(int(m.group(1)), to="year"), t)
    # remaining numbers (keeps a trailing decimal/thousands separator inside the match)
    t = re.sub(r"\d[\d.,]*", lambda m: _say(m.group(0), lang), t)
    # parentheses can be read as STYLE INSTRUCTIONS by VoxCPM2 -> never send them
    t = re.sub(r"\s*\(([^)]*)\)", r", \1,", t)
    t = t.replace("«", '"').replace("»", '"')
    return re.sub(r"\s+", " ", t).strip()

if __name__ == "__main__":
    print(normalize("Il PIL è cresciuto dello 0,3% e lo spread è a 78 punti. Alle 10:30, 2,7 miliardi, 1.250 euro, dal 1° gennaio 2027.", "it"))
    print(normalize("GDP rose 0.3% and the deal is worth €28.4 billion, signed on December 9, 2026 at 10:30.", "en"))


