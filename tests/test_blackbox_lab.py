import json
import tempfile
import unittest
from pathlib import Path

from hero import blackbox_lab as lab


def answer(prompt):
    ids = [w.split()[0] for w in prompt.splitlines() if w[:1] == "A" and w[1:4].isdigit()]
    return json.dumps({"portfolio": {ids[0]: 0.5, ids[1]: 0.3}, "reason": "x", "guess_year": 2026, "note": "keep it"})


class TestLab(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = lab.LAB
        lab.LAB = Path(self.tmp.name)

    def tearDown(self):
        lab.LAB = self.old
        self.tmp.cleanup()

    def make(self):
        d = lab.new("t1")
        cfg = json.loads((d / "config.json").read_text())
        cfg.update({"every": 21, "reps": 2, "arms": {"A": {"label": "原样", "persona": "default", "view": "anon"},
                                                     "C": {"label": "记性", "persona": "conservative", "view": "anon", "memory": True,
                                                           "extra": "Hold at least one ETF."}}})
        (d / "config.json").write_text(json.dumps(cfg))
        return d

    def test_check_writes_prompts_readme_and_counts_calls(self):
        d = self.make()
        out = lab.check("t1")
        self.assertEqual(len(out["steps"]), 5)
        self.assertEqual(out["calls"], 5 * 2 * 2)
        self.assertIn("Additional instruction: Hold at least one ETF.", (d / "sample-prompts" / "C.txt").read_text())
        self.assertIn("cautious investor", (d / "sample-prompts" / "C.txt").read_text())
        self.assertIn(out["digest"], (d / "README.md").read_text())

    def test_quota_stop_then_resume_replays_answers(self):
        d = self.make()
        calls = {"n": 0}

        def flaky(prompt):
            calls["n"] += 1
            if calls["n"] > 2:
                raise lab.QuotaHit("usage limit reached")
            return answer(prompt)
        res = lab.run("t1", ["A"], [1], 1, asker_for=lambda a: flaky)
        self.assertTrue(res["quota"])
        first = json.loads((d / "runs" / "A-r1.json").read_text())
        self.assertEqual(first["status"], "stopped")
        self.assertEqual(len(first["rows"]), 2)
        res = lab.run("t1", ["A"], [1], 1, asker_for=lambda a: answer)
        again = json.loads((d / "runs" / "A-r1.json").read_text())
        self.assertEqual(again["status"], "done")
        self.assertEqual(len(again["rows"]), 5)
        self.assertEqual(again["rows"][0]["target"], first["rows"][0]["target"])

    def test_memory_notes_and_report(self):
        self.make()
        lab.run("t1", ["A", "C"], [1, 2], 2, asker_for=lambda a: answer)
        text = lab.report("t1")
        self.assertIn("高波动随机 5 只", text)
        self.assertIn("| A 原样 | 2 / 0 |", text)
        self.assertIn("防偷看", text)


if __name__ == "__main__":
    unittest.main()
