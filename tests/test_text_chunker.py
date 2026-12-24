"""Clause splits and the pauses stitched between VoxCPM2 chunks.

Pytest is not installed in the VID environment. These TestCase classes
run with unittest, and pytest collects them too.
"""

import unittest

import numpy as np

from narration.text_chunker import (
    CLAUSE_PAUSE_MS,
    EDGE_RMS_THRESHOLD,
    END_FADE_MS,
    END_TAIL_MS,
    KEEP_INTERNAL_PAUSE_MS,
    MAX_INTERNAL_PAUSE_MS,
    MAX_WORDS_PER_CHUNK,
    RMS_THRESHOLD,
    SENTENCE_PAUSE_MS,
    TAIL_MS,
    cap_internal_pauses,
    pause_samples,
    split_paragraph,
    stitch_chunks,
    trim_edges,
)


def _words(text: str) -> int:
    return len(text.split())


class SplitterTests(unittest.TestCase):
    def test_defaults_are_thirty_four_words_and_a_short_clause_pause(self):
        self.assertEqual(MAX_WORDS_PER_CHUNK, 34)
        self.assertEqual(CLAUSE_PAUSE_MS, 60)
        self.assertEqual(SENTENCE_PAUSE_MS, 280)

    def test_short_sentences_stay_whole(self):
        pieces = split_paragraph("Ciao. Come stai? Bene!")
        self.assertEqual(pieces, [
            ("Ciao.", "sentence"),
            ("Come stai?", "sentence"),
            ("Bene!", "end"),
        ])
        self.assertTrue(all(_words(text) < MAX_WORDS_PER_CHUNK for text, _kind in pieces))

    def test_a_short_sentence_keeps_its_commas(self):
        text = "Questa è una frase breve, con una virgola, e resta intera."
        self.assertLess(_words(text), MAX_WORDS_PER_CHUNK)
        self.assertEqual(split_paragraph(text), [(text, "end")])

    def test_semicolon_and_ellipsis_are_sentence_breaks(self):
        pieces = split_paragraph("Prima parte qui; seconda parte qui. Aspetta… poi riprende.")
        self.assertEqual([kind for _text, kind in pieces], ["sentence", "sentence", "end"])
        self.assertEqual(pieces[0][0], "Prima parte qui; seconda parte qui.")
        self.assertEqual(pieces[1][0], "Aspetta…")

    def test_abbreviations_and_decimals_stay_inside_the_sentence(self):
        names = (
            "Il dott. Rossi ha chiamato il sig. Bianchi e l'on. Verdi "
            "secondo l'art. 5 e il n. 3."
        )
        self.assertEqual(split_paragraph(names), [(names, "end")])
        figures = "Il valore è 1.250 miliardi e sale di 0.3 punti. Poi chiude."
        pieces = split_paragraph(figures)
        self.assertEqual([kind for _text, kind in pieces], ["sentence", "end"])
        self.assertIn("1.250", pieces[0][0])
        self.assertIn("0.3", pieces[0][0])
        self.assertNotIn("1.", pieces[0][0].split("1.250")[0])

    def test_long_news_sentence_splits_on_the_colon_and_the_comma(self):
        sentence = (
            "Il governo ha presentato stamattina un disegno di legge sulla semplificazione "
            "amministrativa: le opposizioni hanno chiesto più tempo al parlamento, e le "
            "regioni hanno reagito subito perché il testo cambia i ricorsi mentre le "
            "imprese chiedono regole più chiare per i prossimi mesi."
        )
        self.assertGreater(_words(sentence), 40)
        self.assertLess(_words(sentence), 55)
        pieces = split_paragraph(sentence)
        kinds = [kind for _text, kind in pieces]
        self.assertGreaterEqual(len(pieces), 2)
        self.assertEqual(kinds[-1], "end")
        self.assertIn("clause", kinds)
        for text, kind in pieces:
            if kind == "clause":
                self.assertNotIn(text[-1], ",:—–")
            count = _words(text)
            self.assertGreaterEqual(count, 5, text)
            self.assertLessEqual(count, MAX_WORDS_PER_CHUNK, text)
        self.assertEqual(
            [word.strip(",:—–") for text, _kind in pieces for word in text.split()],
            [word.strip(",:—–") for word in sentence.split()],
        )

    def test_a_comma_before_a_conjunction_wins_when_both_are_central(self):
        sentence = (
            " ".join(["alfa"] * 14)
            + ", "
            + " ".join(["beta"] * 14)
            + ", e "
            + " ".join(["gamma"] * 14)
            + "."
        )
        pieces = split_paragraph(sentence)
        self.assertEqual(pieces[0][1], "clause")
        self.assertTrue(pieces[0][0].endswith("beta"))
        self.assertFalse(pieces[0][0].endswith(","))
        self.assertTrue(pieces[1][0].startswith("e "))
        self.assertTrue(all(_words(text) >= 5 for text, _kind in pieces))

    def test_a_bare_conjunction_splits_when_there_is_no_comma(self):
        sentence = " ".join(["alfa"] * 18) + " ma " + " ".join(["beta"] * 18) + "."
        pieces = split_paragraph(sentence)
        self.assertEqual(len(pieces), 2)
        self.assertEqual(pieces[0], (" ".join(["alfa"] * 18), "clause"))
        self.assertEqual(pieces[1][0], "ma " + " ".join(["beta"] * 18) + ".")
        self.assertEqual(pieces[1][1], "end")

    def test_a_long_span_without_punctuation_splits_on_a_word(self):
        sentence = " ".join(["parola"] * 36) + "."
        pieces = split_paragraph(sentence)
        self.assertEqual(len(pieces), 2)
        self.assertEqual(pieces[0][1], "clause")
        self.assertEqual(pieces[1][1], "end")
        self.assertGreaterEqual(_words(pieces[0][0]), 5)
        self.assertGreaterEqual(_words(pieces[1][0]), 5)
        self.assertLess(_words(pieces[0][0]), 30)

    def test_thirty_four_words_without_punctuation_stay_together(self):
        sentence = " ".join(["parola"] * 34) + "."
        self.assertEqual(_words(sentence), MAX_WORDS_PER_CHUNK)
        self.assertEqual(split_paragraph(sentence), [(sentence, "end")])

    def test_a_clause_split_drops_a_dangling_comma(self):
        sentence = " ".join(["alfa"] * 18) + ", " + " ".join(["beta"] * 18) + "."
        pieces = split_paragraph(sentence)
        self.assertGreater(len(pieces), 1)
        self.assertEqual(pieces[0][1], "clause")
        self.assertFalse(pieces[0][0].endswith(","))
        self.assertNotIn(pieces[0][0][-1], ",;:—–")
        self.assertTrue(pieces[-1][0].endswith("."))

    def test_an_early_comma_does_not_leave_an_orphan(self):
        sentence = "Uno, " + " ".join(["parola"] * 40) + "."
        pieces = split_paragraph(sentence)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(_words(text) >= 5 for text, _kind in pieces))
        self.assertFalse(pieces[0][0] == "Uno,")


class StitchTests(unittest.TestCase):
    def test_clause_and_sentence_pauses_at_48k(self):
        rate = 48000
        clause = pause_samples("clause", rate)
        sentence = pause_samples("sentence", rate)
        self.assertEqual(clause, int(round(rate * CLAUSE_PAUSE_MS / 1000)))
        self.assertEqual(sentence, int(round(rate * SENTENCE_PAUSE_MS / 1000)))
        self.assertEqual(clause, 2880)
        self.assertEqual(sentence, 13440)
        self.assertEqual(pause_samples("end", rate), 0)

        tone_a = np.full(4800, 0.5, dtype=np.float32)
        tone_b = np.full(2400, 0.5, dtype=np.float32)
        joined_clause = stitch_chunks([(tone_a, "clause"), (tone_b, "end")], rate)
        joined_sentence = stitch_chunks([(tone_a, "sentence"), (tone_b, "end")], rate)
        self.assertEqual(joined_clause.shape[0], tone_a.size + clause + tone_b.size)
        self.assertEqual(joined_sentence.shape[0], tone_a.size + sentence + tone_b.size)
        self.assertTrue(np.all(joined_clause[tone_a.size:tone_a.size + clause] == 0))
        self.assertTrue(np.all(joined_sentence[tone_a.size:tone_a.size + sentence] == 0))
        self.assertGreater(joined_sentence.size, joined_clause.size)

    def test_trim_leaves_fifty_milliseconds_of_tail(self):
        rate = 48000
        self.assertEqual(TAIL_MS, 50)
        self.assertEqual(EDGE_RMS_THRESHOLD, 0.006)
        keep = int(round(rate * TAIL_MS / 1000))
        window = int(round(rate * 0.010))
        body = np.full(rate // 10, 0.4, dtype=np.float32)
        audio = np.concatenate([
            np.zeros(int(0.2 * rate), dtype=np.float32),
            body,
            np.zeros(int(0.4 * rate), dtype=np.float32),
        ])
        trimmed = trim_edges(audio, rate)
        self.assertGreaterEqual(trimmed.size, keep + body.size + keep)
        self.assertLessEqual(trimmed.size, keep + body.size + keep + window)
        self.assertTrue(np.any(np.abs(trimmed[keep:keep + body.size] - 0.4) < 1e-6))

    def test_trim_keeps_a_quiet_italian_ending(self):
        rate = 48000
        keep = int(round(rate * TAIL_MS / 1000))
        window = int(round(rate * 0.010))
        body = np.full(rate // 10, 0.4, dtype=np.float32)
        # Soft vocal decay above the edge threshold, and longer than the
        # tail, so a quiet "-ne" is not clipped to the room tail.
        quiet_level = 0.010
        self.assertGreaterEqual(quiet_level, 0.008)
        self.assertLessEqual(quiet_level, 0.015)
        quiet = np.full(int(0.2 * rate), quiet_level, dtype=np.float32)
        audio = np.concatenate([
            np.zeros(int(0.2 * rate), dtype=np.float32),
            body,
            quiet,
            np.zeros(int(0.2 * rate), dtype=np.float32),
        ])
        trimmed = trim_edges(audio, rate)
        self.assertGreater(quiet.size, keep)
        self.assertGreaterEqual(trimmed.size, keep + body.size + quiet.size)
        self.assertLessEqual(trimmed.size, keep + body.size + quiet.size + keep + window)
        quiet_at = keep + body.size
        self.assertTrue(np.allclose(trimmed[quiet_at:quiet_at + quiet.size], quiet, atol=1e-6))

    def test_trim_keeps_a_quiet_syllable_after_a_stop_closure(self):
        rate = 48000
        keep = int(round(rate * TAIL_MS / 1000))
        window = int(round(rate * 0.010))
        body = np.full(rate // 10, 0.4, dtype=np.float32)
        closure = np.zeros(window, dtype=np.float32)
        quiet_level = 0.010
        self.assertGreaterEqual(quiet_level, 0.008)
        self.assertLessEqual(quiet_level, 0.015)
        quiet = np.full(int(0.08 * rate), quiet_level, dtype=np.float32)
        audio = np.concatenate([
            np.zeros(int(0.2 * rate), dtype=np.float32),
            body,
            closure,
            quiet,
            np.zeros(int(0.2 * rate), dtype=np.float32),
        ])
        trimmed = trim_edges(audio, rate)
        expected = keep + body.size + closure.size + quiet.size
        self.assertGreaterEqual(trimmed.size, expected)
        self.assertLessEqual(trimmed.size, expected + keep + window)
        quiet_at = keep + body.size + closure.size
        self.assertTrue(np.allclose(trimmed[quiet_at:quiet_at + quiet.size], quiet, atol=1e-6))

    def _silence_runs_ms(self, audio, rate, threshold=RMS_THRESHOLD):
        window = int(round(rate * 0.010))
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        runs = []
        run = 0
        for start in range(0, samples.size, window):
            piece = samples[start:start + window]
            rms = float(np.sqrt(np.mean(np.square(piece, dtype=np.float64))))
            if rms < threshold:
                run += piece.size
            elif run:
                runs.append(1000.0 * run / rate)
                run = 0
        if run:
            runs.append(1000.0 * run / rate)
        return runs

    def test_internal_480ms_silence_is_shortened_to_about_180ms(self):
        rate = 48000
        body = np.full(int(0.2 * rate), 0.4, dtype=np.float32)
        silence = np.zeros(int(0.480 * rate), dtype=np.float32)
        audio = np.concatenate([body, silence, body])
        capped = cap_internal_pauses(audio, rate)
        runs = self._silence_runs_ms(capped, rate)
        self.assertTrue(runs)
        self.assertAlmostEqual(max(runs), KEEP_INTERNAL_PAUSE_MS, delta=20)
        self.assertLess(capped.size, audio.size)

    def test_internal_150ms_silence_is_left_unchanged(self):
        rate = 48000
        body = np.full(int(0.2 * rate), 0.4, dtype=np.float32)
        silence = np.zeros(int(0.150 * rate), dtype=np.float32)
        audio = np.concatenate([body, silence, body])
        capped = cap_internal_pauses(audio, rate)
        self.assertEqual(capped.size, audio.size)
        runs = self._silence_runs_ms(capped, rate)
        self.assertTrue(runs)
        self.assertAlmostEqual(max(runs), 150, delta=20)
        self.assertLessEqual(max(runs), MAX_INTERNAL_PAUSE_MS)

    def test_stitch_keeps_inserted_clause_and_sentence_gaps(self):
        rate = 48000
        tone_a = np.full(4800, 0.5, dtype=np.float32)
        tone_b = np.full(2400, 0.5, dtype=np.float32)
        clause = pause_samples("clause", rate)
        sentence = pause_samples("sentence", rate)
        joined_clause = stitch_chunks([(tone_a, "clause"), (tone_b, "end")], rate)
        joined_sentence = stitch_chunks([(tone_a, "sentence"), (tone_b, "end")], rate)
        self.assertEqual(joined_clause.shape[0], tone_a.size + clause + tone_b.size)
        self.assertEqual(joined_sentence.shape[0], tone_a.size + sentence + tone_b.size)
        self.assertTrue(np.all(joined_clause[tone_a.size:tone_a.size + clause] == 0))
        self.assertTrue(np.all(joined_sentence[tone_a.size:tone_a.size + sentence] == 0))

    def test_final_chunk_keeps_the_end_decay_tail(self):
        rate = 48000
        self.assertEqual(END_TAIL_MS, 140)
        self.assertEqual(END_FADE_MS, 25)
        body = np.full(int(0.1 * rate), 0.4, dtype=np.float32)
        trail = np.zeros(int(0.4 * rate), dtype=np.float32)
        first = np.concatenate([body, trail])
        last = np.concatenate([body, trail])
        joined = stitch_chunks([(first, "sentence"), (last, "end")], rate)
        tail = int(round(rate * TAIL_MS / 1000.0))
        end_tail = int(round(rate * END_TAIL_MS / 1000.0))
        sentence = pause_samples("sentence", rate)
        window = int(round(rate * 0.010))
        expected = body.size + tail + sentence + body.size + end_tail
        self.assertGreaterEqual(joined.size, expected)
        self.assertLessEqual(joined.size, expected + window)
        gap_start = body.size + tail
        gap_end = gap_start + sentence
        self.assertTrue(np.all(joined[gap_start:gap_end] == 0))
        internal_silence = tail + sentence
        self.assertLess(internal_silence, end_tail + sentence)
        last_body_at = body.size + tail + sentence
        fade = int(round(rate * 0.010))
        self.assertTrue(np.allclose(
            joined[last_body_at + fade:last_body_at + body.size],
            body[fade:],
            atol=1e-3,
        ))
        decay = joined[last_body_at + body.size:]
        self.assertGreaterEqual(decay.size, end_tail - window)
        self.assertGreater(decay.size, tail)
