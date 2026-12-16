import unittest

from hero import loss_line


class LossLineTest(unittest.TestCase):
    def setUp(self):
        self.specs = [{"id": "a-500", "kind": "x"}, {"id": "a-1000", "kind": "x"},
                      {"id": "a-plan-500", "kind": "x", "plan_only": True},
                      {"id": "b-500", "kind": "x", "stop_entries": True},
                      {"id": "c-hold-500", "kind": "x"}]
        self.state = {"a-500": {"closed": [{"paid": 600, "proceeds": 0}], "open": [{"sym": "X"}]},
                      "a-1000": {"closed": [{"paid": 500, "proceeds": 90}]},
                      "a-plan-500": {"closed": [{"paid": 9999, "proceeds": 0}]},
                      "b-500": {"closed": [{"paid": 2000, "proceeds": 0}]},
                      "c-hold-500": {"closed": [{"paid": 100, "proceeds": 300}]},
                      "old-2000": {"closed": [{"paid": 50, "proceeds": 0}]}}

    def test_a_family_over_the_line_names_its_live_ledgers(self):
        rows = {r["family"]: r for r in loss_line.standing(self.specs, self.state)}
        a = rows["a"]
        self.assertEqual((a["net"], a["n"], a["wins"], a["open"]), (-1010.0, 2, 0, 1))   # the plan twin's 9,999 is not counted
        self.assertTrue(a["over"])
        self.assertEqual(a["to_stop"], ["a-500", "a-1000"])

    def test_stopped_gone_and_winning_ledgers_are_not_named(self):
        rows = {r["family"]: r for r in loss_line.standing(self.specs, self.state)}
        self.assertTrue(rows["b"]["over"])
        self.assertEqual((rows["b"]["to_stop"], rows["b"]["stopped"]), ([], ["b-500"]))
        self.assertEqual((rows["c-hold"]["net"], rows["c-hold"]["left"], rows["c-hold"]["over"]), (200.0, 1200.0, False))
        self.assertEqual((rows["old"]["gone"], rows["old"]["to_stop"]), (["old-2000"], []))

    def test_the_line_itself_counts_as_over_and_the_table_says_so(self):
        specs = [{"id": "d-500", "kind": "x"}]
        rows = loss_line.standing(specs, {"d-500": {"closed": [{"paid": 1000, "proceeds": 0}]}})
        self.assertTrue(rows[0]["over"])
        self.assertIn("d-500——收盘后加 stop_entries", loss_line.table(rows))
        self.assertIn("没有过线", loss_line.table(loss_line.standing(specs, {})))


if __name__ == "__main__":
    unittest.main()
