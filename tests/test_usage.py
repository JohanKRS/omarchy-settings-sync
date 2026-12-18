import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from usage import CodexMeter, claude_turn, number, summary


class UsageTest(unittest.TestCase):
    def test_claude_counts_cache_reads_and_writes_as_input(self):
        self.assertEqual(claude_turn({"input_tokens": 5, "cache_creation_input_tokens": 95,
                                      "cache_read_input_tokens": 900, "output_tokens": 40}),
                         {"input": 1000, "cached": 900, "written": 95, "output": 40})
        for empty in (None, {}, {"input_tokens": 0}, {"input_tokens": "many"}, []):
            with self.subTest(empty=empty):
                self.assertIsNone(claude_turn(empty))

    def test_codex_turn_is_the_growth_of_the_thread_total(self):
        meter = CodexMeter()
        def report(total, last):
            keys = ("inputTokens", "cachedInputTokens", "outputTokens")
            return {"total": dict(zip(keys, total)), "last": dict(zip(keys, last)), "modelContextWindow": 1}
        meter.start()
        meter.update(report((5000, 4000, 100), (1000, 800, 50)))  # first report after the server started
        meter.update(report((7000, 5800, 150), (2000, 1800, 50)))
        meter.update(report((7000, 5800, 150), (2000, 1800, 50)))  # repeated report, nothing new
        meter.review()
        self.assertEqual(meter.result(), {"input": 3000, "cached": 2600, "output": 100, "reviews": 1})
        meter.start()
        self.assertIsNone(meter.result())
        meter.update(report((9000, 7700, 180), (2000, 1900, 30)))
        self.assertEqual(meter.result(), {"input": 2000, "cached": 1900, "output": 30})
        meter.restart()
        meter.start()
        meter.update(report((100, 0, 10), (100, 0, 10)))  # a new server counts from its own start
        self.assertEqual(meter.result(), {"input": 100, "cached": 0, "output": 10})
        meter.update(None)
        meter.update({"total": "bad"})
        self.assertEqual(meter.result()["input"], 100)

    def test_summary_names_the_cache_share_and_the_counts(self):
        share, detail = summary({"input": 84512, "cached": 80000, "output": 1200, "reviews": 2})
        self.assertEqual(share, "95% from cache")
        self.assertIn(number(84512), detail)
        self.assertIn("84\u202f512", detail)
        self.assertIn("2 approvals", detail)
        self.assertEqual(summary(None), ("", None))
        self.assertEqual(summary({"input": 0}), ("", None))


if __name__ == "__main__":
    unittest.main()
