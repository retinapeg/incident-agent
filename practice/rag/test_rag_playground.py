import math
import unittest

import rag_playground as rp


class Step1Tokenize(unittest.TestCase):
    def test_lowercases_and_drops_stopwords(self):
        self.assertEqual(rp.tokenize("The CPU is HIGH!"), ["cpu", "high"])

    def test_keeps_digits_and_order(self):
        self.assertEqual(rp.tokenize("Disk at 90 percent"), ["disk", "at", "90", "percent"])


class Step2TermCounts(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(rp.term_counts(["cpu", "high", "cpu"]), {"cpu": 2, "high": 1})

    def test_empty(self):
        self.assertEqual(rp.term_counts([]), {})


class Step3DocumentFrequency(unittest.TestCase):
    def test_counts_docs_not_occurrences(self):
        docs = {"a": "restart restart restart", "b": "restart disk", "c": "disk"}
        self.assertEqual(rp.document_frequency(docs), {"restart": 2, "disk": 2})

    def test_real_docs(self):
        df = rp.document_frequency(rp.DOCS)
        self.assertEqual(df["restart"], 1)
        self.assertEqual(df["restarting"], 2)
        self.assertEqual(df["server"], 1)


class Step4Idf(unittest.TestCase):
    def test_formula(self):
        self.assertAlmostEqual(rp.idf("x", {"x": 1}, 4), math.log(5 / 2) + 1)

    def test_rare_beats_common(self):
        df = {"rare": 1, "common": 4}
        self.assertGreater(rp.idf("rare", df, 4), rp.idf("common", df, 4))

    def test_unseen_token(self):
        self.assertAlmostEqual(rp.idf("zzz", {}, 4), math.log(5) + 1)


class Step5Score(unittest.TestCase):
    def test_zero_when_no_overlap(self):
        df = rp.document_frequency(rp.DOCS)
        self.assertEqual(rp.score("payments database", rp.DOCS["RB-205#disk"], df, 4), 0)

    def test_counts_repeats_in_text_not_query(self):
        df = {"cpu": 1}
        s1 = rp.score("cpu", "cpu cpu", df, 4)
        s2 = rp.score("cpu cpu cpu", "cpu cpu", df, 4)
        self.assertAlmostEqual(s1, 2 * rp.idf("cpu", df, 4))
        self.assertAlmostEqual(s1, s2)


class Step6Search(unittest.TestCase):
    def test_top_result(self):
        results = rp.search("restart report-worker service approval", rp.DOCS, k=2)
        self.assertEqual(results[0][0], "RB-101#restart")

    def test_k_and_order(self):
        results = rp.search("restart database change request", rp.DOCS, k=3)
        self.assertLessEqual(len(results), 3)
        scores = [s for _, s in results]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_skips_zero_scores(self):
        self.assertEqual(rp.search("kubernetes", rp.DOCS), [])

    def test_does_not_modify_docs(self):
        before = dict(rp.DOCS)
        rp.search("disk", rp.DOCS)
        self.assertEqual(rp.DOCS, before)

    def test_tie_break_by_id(self):
        docs = {"b": "disk", "a": "disk"}
        self.assertEqual([d for d, _ in rp.search("disk", docs, k=2)], ["a", "b"])


class Step7BuildPrompt(unittest.TestCase):
    def test_contains_citations_question_and_rule(self):
        p = rp.build_prompt("Can I restart the payments database?", rp.DOCS, k=1)
        lines = p.split("\n")
        self.assertTrue(lines[0].startswith("[RB-310#db] Never restart"))
        self.assertEqual(lines[1], "Question: Can I restart the payments database?")
        self.assertIn('say "I don\'t know"', lines[2])
        self.assertEqual(len(lines), 3)

    def test_no_sources(self):
        p = rp.build_prompt("kubernetes?", rp.DOCS)
        self.assertTrue(p.startswith("Question: kubernetes?"))


if __name__ == "__main__":
    unittest.main()
